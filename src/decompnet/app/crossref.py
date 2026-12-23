"""The same game on another platform: pair its functions across projects, so an agent starts from matched C.

Machine code is never alike across processors, but a function's text strings, its unusual number constants and what
it calls survive. Functions are paired by the strings and constants they share, then outward along the calls (two
unpaired functions that sit in the same place between paired ones). A pair only puts the other platform's matched C
in a function's brief, as a reference: this platform's compiler judges every match, so a wrong pair costs a look and
nothing else. No tokens: it reads the projects' own files.
"""

from __future__ import annotations

import bisect
import collections
import json
import logging
import math
import pickle
import re
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..network import NetworkError

log = logging.getLogger("decompdecomp")

TTL = 30 * 60          # pairs are worked out again after this long (splits, renames)
APART_FROM = 3000      # functions in the database, from which the work runs in a helper process
APART_SECONDS = 900
_one_helper = threading.Lock()
FIRST_WAIT = 60        # longest a brief waits for the first pairing of a project
SAME_GAME_STRINGS = 300   # distinct strings two projects share, and this part of the smaller one's: the same game
SAME_GAME_SHARE = 0.25
SAME_SHAPE_PAIRS = 30    # two handheld games are one: this many functions pair, and this share of the calls between
SAME_SHAPE_CALLS = 0.6   # them agree
ORDER_GAP = 6            # the longest run of functions paired by their order alone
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
        tokens, calls, held = set(), [], []
        for reloc in entry.get("relocs") or ():
            symbol = reloc[2]
            if not isinstance(symbol, str):
                continue
            data = re.match(r"_{1,2}D_([0-9A-Fa-f]{8})", symbol)
            if data:
                held.append(f"D_{data.group(1)}")
                if found := _token(read, int(data.group(1), 16), "<"):
                    tokens.add(found)
            elif symbol in entries:
                calls.append(symbol)
        out[r["name"]] = (tokens, calls, held)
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
        out[r["name"]] = (tokens, re.findall(r"\bbl? +([A-Za-z_]\w*)", text),
                          re.findall(r"\b((?:lbl|D)_[0-9A-F]{8})", text))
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
        out[r["name"]] = (tokens, re.findall(r"\bjal?\s+([A-Za-z_]\w*)", text),
                          re.findall(r"%(?:hi|lo|gp_rel)\((D_[0-9A-F]{8})", text))
    return out


# -------------------------------------------------------------------- the handhelds: paired by the shape of the code

_PLAIN_IMMEDIATES = {0, 1, 2, 3, 4, 8, 16, 24, 32, 0xFF}


def _literal(value: int) -> str | None:
    """A number both builds would hold: not an address, not a mask or round number every game has."""
    if value < 0x101 or 0x01000000 <= value < 0x0B000000 or value >= 0xFFFF0000:
        return None
    if bin(value).count("1") <= 2 or bin(value + 1).count("1") == 1 or value == 0xFF00:
        return None
    return f"i:{value:X}"


def _text(data: bytes, at: int) -> str | None:
    text = data[at:at + 96].split(b"\0")[0]
    if 3 <= len(text) < 95 and all(32 <= c < 127 for c in text) and sum(chr(c).isalpha() for c in text) >= 3:
        return "s:" + text.decode().lower()
    return None


def _gba(net, proj, rows) -> dict:
    """Struct fields, immediates, literals and calls from each function's assembly (ROM at 0x08000000)."""
    rom = (Path(proj["root"]) / "rom.gba").read_bytes()
    out = {}
    for r in rows:
        asm, tokens, shape = r["asm"] or "", set(), collections.Counter()
        for word in re.findall(r"\.4byte\s+0x([0-9A-Fa-f]+)", asm):
            value = int(word, 16)
            if 0x08000000 <= value < 0x08000000 + len(rom):
                if found := _text(rom, value - 0x08000000):
                    tokens.add(found)
            elif found := _literal(value):
                tokens.add(found)
        for line in asm.splitlines():
            line = line.split("@")[0].strip()
            if m := re.match(r"(?:ldr|str)(s?[bh])?\s+\w+,\s*\[(\w+),\s*#0x([0-9A-Fa-f]+)\]", line):
                if m[2] not in ("sp", "pc") and int(m[3], 16):
                    shape[f"o:{(m[1] or 'w')[-1]}:{int(m[3], 16)}"] += 1
            elif m := re.match(r"(?:cmp|movs|adds|subs)\s+(?:r\d+,\s*)+#0x([0-9A-Fa-f]+)", line):
                if int(m[1], 16) not in _PLAIN_IMMEDIATES:
                    shape[f"i:{int(m[1], 16)}"] += 1
        out[r["name"]] = (tokens, re.findall(r"\bbl\s+([A-Za-z_]\w*)", asm), [], shape)
    return out


def _arm_shape(code: bytes, start: int, size: int, thumb: bool) -> tuple[collections.Counter, list[int]]:
    """(struct fields and immediates, offsets of the literal words) of one function of the ARM9 program."""
    shape, pool = collections.Counter(), []
    if thumb:
        for at in range(start, start + size - 1, 2):
            h = struct.unpack_from("<H", code, at)[0]
            top, imm5 = h >> 11, (h >> 6) & 31
            if h & 0xF800 == 0x4800:
                pool.append(((at + 4) & ~3) + (h & 0xFF) * 4)
            elif top in (0b01100, 0b01101) and imm5:
                shape[f"o:w:{imm5 * 4}"] += 1
            elif top in (0b01110, 0b01111) and imm5:
                shape[f"o:b:{imm5}"] += 1
            elif top in (0b10000, 0b10001) and imm5:
                shape[f"o:h:{imm5 * 2}"] += 1
            elif top in (0b00100, 0b00101, 0b00110, 0b00111) and (h & 255) not in _PLAIN_IMMEDIATES:
                shape[f"i:{h & 255}"] += 1
        return shape, pool
    for at in range(start, start + size - 3, 4):
        w = struct.unpack_from("<I", code, at)[0]
        rn = (w >> 16) & 15
        if w >> 28 == 15:
            continue
        if w & 0x0F7F0000 == 0x051F0000:
            pool.append(at + 8 + (1 if w & 0x00800000 else -1) * (w & 0xFFF))
        elif (w >> 25) & 7 == 0b010 and rn not in (13, 15) and w & 0xFFF:
            shape[f"o:{'b' if w & (1 << 22) else 'w'}:{w & 0xFFF}"] += 1
        elif (w >> 25) & 7 == 0 and w & 0x90 == 0x90 and w & 0x60 and w & (1 << 22) and rn not in (13, 15):
            if offset := ((w >> 4) & 0xF0) | (w & 15):
                shape[f"o:{'b' if w & 0x60 == 0x40 else 'h'}:{offset}"] += 1
        elif (w >> 25) & 7 == 1 and (w >> 21) & 15 in (2, 4, 10, 13) and rn != 13:  # sub, add, cmp, mov
            turn, value = ((w >> 8) & 15) * 2, w & 255
            value = ((value >> turn) | (value << (32 - turn))) & 0xFFFFFFFF
            if value not in _PLAIN_IMMEDIATES:
                shape[f"i:{value}"] += 1
    return shape, pool


def _nds(net, proj, rows) -> dict:
    """The same from a DS game's ARM9 program and its analysis (dsd's symbols and relocations); no overlays."""
    root = Path(proj["root"])
    version = json.loads(proj["config"])["version"]
    program = next(p for p in (root / "extract").glob("*/arm9/arm9.bin") if p.parts[-3].lower() == version.lower())
    code, base = program.read_bytes(), 0x02000000
    conf = root / "config" / version.lower() / "arm9"
    symbols, calls = {}, {}
    for m in re.finditer(r"^(\S+) kind:function\((arm|thumb),size=0x([0-9a-f]+)\) addr:0x([0-9a-f]+)",
                         (conf / "symbols.txt").read_text(encoding="utf-8"), re.M):
        symbols[int(m[4], 16)] = (m[1], m[2], int(m[3], 16))
    for m in re.finditer(r"^from:0x([0-9a-f]+) kind:\S*call\S* to:0x([0-9a-f]+)",
                         (conf / "relocs.txt").read_text(encoding="utf-8"), re.M):
        calls[int(m[1], 16)] = int(m[2], 16)
    wanted, froms, out = {r["name"] for r in rows}, sorted(calls), {}
    for address, (name, mode, size) in symbols.items():
        if name not in wanted or not base <= address <= base + len(code) - size:
            continue
        shape, pool = _arm_shape(code, address - base, size, mode == "thumb")
        tokens = set()
        for at in pool:
            if address - base <= at <= len(code) - 4 and at < address - base + size:
                value = struct.unpack_from("<I", code, at)[0]
                if base <= value < base + len(code):
                    if found := _text(code, value - base):
                        tokens.add(found)
                elif found := _literal(value):
                    tokens.add(found)
        inside = froms[bisect.bisect_left(froms, address):bisect.bisect_left(froms, address + size)]
        out[name] = (tokens, [symbols[calls[a]][0] for a in inside if calls[a] in symbols], [], shape)
    return out


_HANDHELDS = ("gba", "nds")
SHAPE_SIMILAR, SHAPE_MARGIN = 0.5, 1.15


def _shape_seeds(one: dict, two: dict) -> dict:
    """The functions that are each other's clear best by what survives a change of compiler: the struct fields they
    read and write, their constants and their calls, rarer ones weighing more."""
    features = []
    for functions in (one, two):
        found = {}
        for name, row in functions.items():
            shape = collections.Counter(row[4])
            for token in row[1]:
                shape["t:" + token] += 2
            found[name] = shape
        features.append(found)
    spread = collections.Counter(k for found in features for c in found.values() for k in c)
    total = sum(map(len, features)) + 1

    def vector(c):
        return {k: min(v, 4) ** 0.5 * math.log(total / (spread[k] + 1)) for k, v in c.items()}

    a_side, b_side = ({n: vector(c) for n, c in found.items() if sum(c.values()) >= 4} for found in features)
    holders = collections.defaultdict(list)
    for name, v in b_side.items():
        for k in v:
            holders[k].append(name)
    lengths = [{n: math.sqrt(sum(x * x for x in v.values())) for n, v in side.items()} for side in (a_side, b_side)]
    scores = {}
    for a, v in a_side.items():
        dots: dict = collections.defaultdict(float)
        for k, x in v.items():
            for b in holders.get(k, ()):
                dots[b] += x * b_side[b][k]
        for b, dot in dots.items():
            if 0.25 < (one[a][0] or 1) / (two[b][0] or 1) < 4 and lengths[0][a] and lengths[1][b]:
                calls = (len(one[a][2]) + 1) / (len(two[b][2]) + 1)
                scores[a, b] = dot / (lengths[0][a] * lengths[1][b]) * (1.0 if 0.5 <= calls <= 2 else 0.7)
    return _mutual({k: s for k, s in scores.items() if s >= SHAPE_SIMILAR}, SHAPE_SIMILAR, SHAPE_MARGIN)


# ------------------------------------------------- the consoles: struct fields, whole numbers and each code's address

_FIELD_MAX = 0x4000


def _number_at(value: int, shape: collections.Counter, constants: set, small: bool = True) -> None:
    value &= 0xFFFFFFFF
    if small and value not in _PLAIN_IMMEDIATES and value < 0x10000:
        shape[f"i:{value}"] += 1
    if found := _literal(value):
        constants.add(found)


def _xbox_more(net, proj, names: set) -> dict:
    """name -> (fields and immediates, whole numbers, address), from the program's x86 code."""
    import capstone
    from capstone import x86

    root = Path(proj["root"])
    manifest = json.loads((root / ".decomp.wtf.json").read_text(encoding="utf-8"))
    info = json.loads((root / "config" / manifest["version"] / "functions.json").read_text(encoding="utf-8"))
    code = (root / info["exe"]).read_bytes()
    md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
    md.detail = True
    out = {}
    for unit in info["units"].values():
        for f in unit:
            if f["name"] not in names:
                continue
            shape, constants = collections.Counter(), set()
            for ins in md.disasm(code[f["offset"]:f["offset"] + f["size"]], f["addr"]):
                jumps = ins.mnemonic in ("call", "ret") or ins.mnemonic.startswith("j")
                on_stack = bool(ins.operands) and ins.operands[0].type == x86.X86_OP_REG and \
                    ins.operands[0].reg == x86.X86_REG_ESP
                for op in ins.operands:
                    if op.type == x86.X86_OP_MEM and op.mem.base not in (0, x86.X86_REG_ESP, x86.X86_REG_EBP) \
                            and 0 < op.mem.disp < _FIELD_MAX:
                        shape[f"o:{op.mem.disp}"] += 1
                    elif op.type == x86.X86_OP_IMM and not jumps:
                        _number_at(op.imm, shape, constants, small=not on_stack)
            out[f["name"]] = (shape, constants, f["addr"])
    return out


def _gamecube_more(net, proj, names: set) -> dict:
    """The same from a dtk project's PowerPC assembly."""
    root = Path(proj["root"])
    version = json.loads(proj["config"])["version"]
    out, name, high = {}, None, {}
    for path in (root / "build" / version / "asm").rglob("*.s"):
        for line in path.read_text(errors="replace", encoding="utf-8").splitlines():
            if line.startswith(".fn "):
                name, high = line.split()[1].rstrip(","), {}
                if name in names:
                    out[name] = (collections.Counter(), set(), [0])
                continue
            if line.startswith(".endfn"):
                name = None
            if name not in out:
                continue
            shape, constants, at = out[name]
            if not at[0] and (m := re.match(r"/\* ([0-9A-F]{8})", line)):
                at[0] = int(m[1], 16)
            text = line.split("*/")[-1].strip()
            if m := re.match(r"(?:lwz|stw|lbz|stb|lhz|lha|sth|lfs|stfs|lfd|stfd)u?x? +\w+, (-?0x[0-9a-f]+|\d+)\((r\d+)\)",
                             text):
                if m[2] not in ("r0", "r1", "r2", "r13") and 0 < int(m[1], 0) < _FIELD_MAX:
                    shape[f"o:{int(m[1], 0)}"] += 1
            elif m := re.match(r"lis (r\d+), (-?0x[0-9a-f]+|-?\d+)$", text):
                high[m[1]] = int(m[2], 0) << 16
            elif m := re.match(r"(addi|ori) (r\d+), (r\d+), (-?0x[0-9a-f]+|-?\d+)$", text):
                if m[3] in high:
                    value = int(m[4], 0)
                    _number_at(high[m[3]] + value if m[1] == "addi" else high[m[3]] | value, shape, constants,
                               small=False)
            elif m := re.match(r"(?:li|cmpwi|cmplwi|mulli|subi) +(?:cr\d, )?r\d+, (?:r\d+, )?(0x[0-9a-f]+|\d+)$", text):
                if int(m[1], 0) < 0x10000:
                    _number_at(int(m[1], 0), shape, constants)
    return {n: (shape, constants, at[0]) for n, (shape, constants, at) in out.items()}


def _ps2_more(net, proj, names: set) -> dict:
    """The same from a splat project's MIPS assembly."""
    out = {}
    for r in net.store.all("SELECT name, asm, vram FROM functions WHERE project_id=?", proj["id"]):
        if r["name"] not in names:
            continue
        shape, constants, high = collections.Counter(), set(), {}
        for line in (r["asm"] or "").splitlines():
            text = line.split("*/")[-1].strip()
            if m := re.match(r"(?:lw|sw|lb|lbu|sb|lh|lhu|sh|lwc1|swc1|ld|sd|lq|sq) +\$\w+, (0x[0-9A-F]+)\(\$(\w+)\)",
                             text):
                if m[2] not in ("sp", "gp", "29", "28") and 0 < int(m[1], 0) < _FIELD_MAX:
                    shape[f"o:{int(m[1], 0)}"] += 1
            elif m := re.match(r"lui +\$(\w+), \(?(0x[0-9A-F]+)", text):
                value = int(m[2], 0)
                high[m[1]] = value << 16 if value <= 0xFFFF else value & 0xFFFF0000
            elif m := re.match(r"(addiu|ori) +\$\w+, \$(\w+), \(?(-?0x[0-9A-F]+)", text):
                value = int(m[3], 0)
                if m[2] in high:
                    _number_at(high[m[2]] + (value & 0xFFFF if m[1] == "ori" else value), shape, constants, small=False)
                elif m[2] == "zero" and 0 < value < 0x10000:
                    _number_at(value, shape, constants)
            elif m := re.match(r"slti?u? +\$\w+, \$\w+, (0x[0-9A-F]+)", text):
                if int(m[1], 0) not in _PLAIN_IMMEDIATES:
                    shape[f"i:{int(m[1], 0)}"] += 1
        out[r["name"]] = (shape, constants, r["vram"] or 0)
    return out


def _with_more(base, more):
    """A console's extractor: its text, decimals and calls, with whole numbers, the code's shape and its address."""
    def extract(net, proj, rows) -> dict:
        found = base(net, proj, rows)
        added = more(net, proj, set(found))
        none = (collections.Counter(), set(), 0)
        return {name: (tokens | added.get(name, none)[1], calls, held, added.get(name, none)[0],
                       added.get(name, none)[2])
                for name, (tokens, calls, held) in found.items()}
    return extract


def _by_order(pairs: dict, one: dict, two: dict) -> dict:
    """Compilers keep a source file's functions in order: between two pairs that are in order on both sides, equally
    many functions of fitting sizes pair up, one by one."""
    a_list = sorted(one, key=lambda n: one[n][5])
    b_list = sorted(two, key=lambda n: two[n][5])
    at = {n: i for i, n in enumerate(b_list)}
    out, used = dict(pairs), set(pairs.values())
    anchors = [(i, at[out[a]]) for i, a in enumerate(a_list) if a in out]
    for (i, j), (k, m) in zip(anchors, anchors[1:]):
        gap = k - i - 1
        if not 1 <= gap <= ORDER_GAP or m - j - 1 != gap:
            continue
        found = [(a_list[i + 1 + t], b_list[j + 1 + t]) for t in range(gap)]
        if all(a not in out and b not in used and 0.5 < (one[a][0] or 1) / (two[b][0] or 1) < 2 for a, b in found):
            for a, b in found:
                out[a] = b
                used.add(b)
    return out


_EXTRACT = {"xbox": ("Xbox", _with_more(_xbox, _xbox_more)),
            "gc": ("GameCube", _with_more(_gamecube, _gamecube_more)),
            "wii": ("Wii", _with_more(_gamecube, _gamecube_more)), "ps2": ("PS2", _with_more(_ps2, _ps2_more)),
            "gba": ("GBA", _gba), "nds": ("DS", _nds)}


def _platform(proj) -> str:
    try:
        return json.loads(proj["config"]).get("platform") or ""
    except (ValueError, TypeError, KeyError):
        return ""


def _functions(net, proj) -> dict[str, tuple]:
    """name -> (instructions, tokens, calls to other functions here, globals named), each in order."""
    rows = net.store.all("SELECT name, status, n_insns, asm, vram, rom_offset FROM functions WHERE project_id=? "
                         "AND status != 'asm'", proj["id"])
    found = _EXTRACT[_platform(proj)][1](net, proj, rows)
    sizes = {r["name"]: r["n_insns"] for r in rows}
    return {n: (sizes[n], tokens, [c for c in dict.fromkeys(calls) if c in found and c != n],
                list(dict.fromkeys(held)), *shape)
            for n, (tokens, calls, held, *shape) in found.items()}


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
        for name, (_, tokens, *_) in functions.items():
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
    for name, (_, _, calls, *_) in functions.items():
        for called in calls:
            out[called].append(name)
    return out


def pair(one: dict, two: dict) -> tuple[dict, set]:
    """(a -> b for two projects' functions, the a's paired by what they hold rather than by the calls)."""
    seeds = _seeds(one, two)
    if len(next(iter(one.values()), ())) > 4 and len(next(iter(two.values()), ())) > 4:  # the handhelds' shapes
        taken = set(seeds.values())
        seeds |= {a: b for a, b in _shape_seeds(one, two).items() if a not in seeds and b not in taken}
    pairs = _spread(one, two, seeds)
    if len(next(iter(one.values()), ())) > 5 and len(next(iter(two.values()), ())) > 5:  # addresses: the consoles'
        pairs = _by_order(pairs, one, two)
    return pairs, set(seeds)


def _spread(one: dict, two: dict, seeds: dict) -> dict:
    """From the sure pairs outward along the calls."""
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
            return pairs
        pairs.update(new)


def _same_game(one: dict, two: dict) -> bool:
    strings = [{t for _, tokens, *_ in f.values() for t in tokens if t.startswith("s:")} for f in (one, two)]
    shared = len(strings[0] & strings[1])
    return shared >= SAME_GAME_STRINGS and shared >= SAME_GAME_SHARE * min(map(len, strings))


def _same_shapes(one: dict, two: dict, pairs: dict) -> bool:
    """Two handheld programs hold too little text to tell by it: enough of their functions pair, and the calls
    between the paired ones lead to each other."""
    good = total = 0
    for a, b in pairs.items():
        for called in one[a][2]:
            if called in pairs:
                total += 1
                good += pairs[called] in two[b][2]
    return len(pairs) >= SAME_SHAPE_PAIRS and total > 0 and good >= SAME_SHAPE_CALLS * total


def _calls_and_globals(net, proj) -> dict[str, tuple]:
    return {n: (v[2], v[3]) for n, v in _functions(net, proj).items()}


def _search(net, proj) -> tuple[dict, dict, dict]:
    """(refs, names, the other projects' functions) for one project: everything _build keeps."""
    mine = _functions(net, proj)
    refs: dict[str, list] = collections.defaultdict(list)
    known: dict[int, dict] = {}
    searched: dict[int, dict] = {}
    groups = net.linked_projects()
    linked = groups.get(proj["slug"])
    for other in net.store.all("SELECT * FROM projects WHERE id != ?", proj["id"]):
        if _platform(other) not in _EXTRACT or \
                (_platform(other) in _HANDHELDS) != (_platform(proj) in _HANDHELDS):
            continue
        if groups.get(other["slug"]) != linked:  # in another group, or one is in a group and the other isn't
            continue
        if not linked and _platform(other) == _platform(proj):
            continue
        try:
            theirs = _functions(net, other)
            handheld = _platform(proj) in _HANDHELDS
            if not linked and not handheld and not _same_game(mine, theirs):
                continue
            pairs, strong = pair(mine, theirs)
            if not linked and handheld and not _same_shapes(mine, theirs, pairs):
                continue
        except Exception:  # a project that can't be read now (moved, half set up) is never in the way
            log.exception("cross-platform pairs: %s can't be read", other["slug"])
            continue
        for a, b in pairs.items():
            refs[a].append((other["id"], b, a in strong))
        known[other["id"]] = _names(mine, theirs, pairs)
        searched[other["id"]] = theirs
        log.info("cross-platform pairs: %s with %s: %d (%d by strings and constants)",
                 proj["slug"], other["slug"], len(pairs), len(strong))
    return dict(refs), known, searched


def apart(net, job: str, proj):
    """`job(net, proj)`, in a process of its own when the database is large enough for its memory to matter."""
    here = globals()[job]
    if net.store.one("SELECT COUNT(*) AS n FROM functions")["n"] < APART_FROM:
        return here(net, proj)
    command = [sys.executable, "-I", str(Path(__file__).with_name("pairworker.py"))]
    asked = pickle.dumps((net.store.path, net.linked_projects(), job, dict(proj)))
    try:
        with _one_helper:  # two at once would want twice the memory
            done = subprocess.run(command, input=asked, capture_output=True, timeout=APART_SECONDS,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for line in done.stderr.decode("utf-8", "replace").splitlines():
            log.info("%s", line)
        done.check_returncode()
        return pickle.loads(done.stdout)
    except (OSError, subprocess.SubprocessError, pickle.UnpicklingError, EOFError):
        log.exception("cross-platform pairs: the helper process failed, so doing it here")
        return here(net, proj)


def _build(net, proj, state: dict) -> None:
    try:
        state["refs"], state["names"], state["functions"] = apart(net, "_search", proj)
    except Exception:
        log.exception("cross-platform pairs for %s failed", proj["slug"])
    finally:
        state["ready"].set()


def _names(mine: dict, theirs: dict, pairs: dict) -> dict[str, str]:
    """Their symbol -> mine: the paired functions, and the globals that stand in the same places in them."""
    votes: dict = collections.defaultdict(collections.Counter)
    for a, b in pairs.items():
        x, y = mine[a], theirs[b]
        if len(x) > 3 and len(x[3]) == len(y[3]):
            for here, there in zip(x[3], y[3]):
                votes[there][here] += 1
    out = {}
    for there, found in votes.items():
        best = found.most_common(2)
        if len(best) == 1 or best[0][1] >= 1.5 * best[1][1]:
            out[there] = best[0][0]
    for a, b in pairs.items():  # (a Windows program's C names have an underscore its source doesn't)
        out[b[1:] if b.startswith("_func_") else b] = a
    return out


def names(net, proj, other_id: int) -> dict[str, str]:
    """For one other platform's project: its symbols -> this project's (references() works them out)."""
    references(net, proj)
    return _cache.get((id(net), proj["id"]), {}).get("names", {}).get(other_id, {})


def references(net, proj) -> dict[str, list]:
    """name -> [(other project's id, its function's name, paired by strings)] for a project's functions."""
    key = (id(net), proj["id"])
    with _lock:
        state = _cache.get(key)
        if state is None or (state["ready"].is_set() and time.time() - state["at"] > TTL):
            fresh = {"at": time.time(), "ready": threading.Event(), "refs": state["refs"] if state else {},
                     "names": state.get("names", {}) if state else {},
                     "functions": state.get("functions", {}) if state else {}}
            _cache[key] = state = fresh
            threading.Thread(target=_build, args=(net, proj, fresh), daemon=True, name="crossref").start()
    if not state["refs"]:
        state["ready"].wait(FIRST_WAIT)
    return _marked(net, proj, state["refs"])


# ------------------------------------------------------------------------------- what agents and the owner add

def forget() -> None:
    """Pair again (the owner changed which projects are linked)."""
    with _lock:
        _cache.clear()


_MARKS = ("CREATE TABLE IF NOT EXISTS pair_marks(project_id INTEGER, function TEXT, other_id INTEGER, "
          "other_function TEXT, good INTEGER, agent TEXT, at REAL)")


def _marks(net, project_id: int) -> list[tuple[str, int, str, bool]]:
    """(function here, other project's id, function there, right or wrong), oldest first, from either side."""
    try:
        rows = net.store.all("SELECT * FROM pair_marks WHERE project_id=? OR other_id=? ORDER BY at", project_id,
                             project_id)
    except sqlite3.Error:  # none yet
        return []
    return [(r["function"], r["other_id"], r["other_function"], bool(r["good"])) if r["project_id"] == project_id
            else (r["other_function"], r["project_id"], r["function"], bool(r["good"])) for r in rows]


def mark(net, proj, fn, other_slug_or_id, other_name: str, good: bool, agent: str) -> str:
    """An agent's (or the owner's) word on a pair: wrong ones are dropped, right ones come first."""
    other = next((p for p in net.store.all("SELECT * FROM projects WHERE id != ?", proj["id"])
                  if other_slug_or_id in (p["slug"], p["id"])), None)
    row = other and net.store.one("SELECT name FROM functions WHERE project_id=? AND name=?", other["id"], other_name)
    if row is None:
        raise NetworkError("name the other project (as counterpart() gives it) and a function it has")
    with net.store.tx() as db:
        db.execute(_MARKS)
        db.execute("INSERT INTO pair_marks VALUES(?,?,?,?,?,?,?)",
                   (proj["id"], fn["name"], other["id"], other_name, int(good), agent, time.time()))
    return (f"Recorded: {fn['name']} and {other_name} ({other['slug']}) "
            + ("are the same function." if good else "are not the same function; it isn't offered again."))


def _marked(net, proj, refs: dict) -> dict:
    marks = _marks(net, proj["id"])
    if not marks:
        return refs
    out = {name: list(found) for name, found in refs.items()}
    for mine, other_id, theirs, good in marks:
        kept = [r for r in out.get(mine, []) if (r[0], r[1]) != (other_id, theirs)]
        if good:
            kept = [(other_id, theirs, True), *(r for r in kept if r[0] != other_id)]
        out[mine] = kept
    return out


def matched_names(net, proj) -> list[str]:
    """The functions whose counterpart on another platform is matched: what the "paired" claim order takes first."""
    if _platform(proj) not in _EXTRACT:
        return []
    refs = references(net, proj)
    done = {}
    for found in refs.values():
        for other_id, _name, _strong in found:
            if other_id not in done:
                done[other_id] = {r["name"] for r in net.store.all(
                    "SELECT name FROM functions WHERE project_id=? AND status='matched'", other_id)}
    return [name for name, found in refs.items() if any(r[1] in done[r[0]] for r in found)]


def left(net, proj) -> dict:
    """For the project page: the open functions whose counterpart elsewhere is matched, in all and by where."""
    if _platform(proj) not in _EXTRACT:
        return {"supported": False}
    refs = references(net, proj)
    open_ = {r["name"] for r in net.store.all("SELECT name FROM functions WHERE project_id=? AND status='open'",
                                              proj["id"])}
    where: collections.Counter = collections.Counter()
    done: dict[int, tuple] = {}
    total = 0
    for name in open_ & refs.keys():
        found = set()
        for other_id, theirs, _strong in refs[name]:
            if other_id not in done:
                other = net.store.one("SELECT * FROM projects WHERE id=?", other_id)
                done[other_id] = (_EXTRACT[_platform(other)][0], {r["name"] for r in net.store.all(
                    "SELECT name FROM functions WHERE project_id=? AND status='matched'", other_id)})
            label, matched = done[other_id]
            if theirs in matched:
                found.add(label)
        total += bool(found)
        where.update(found)
    ready = _cache.get((id(net), proj["id"]), {}).get("ready")
    return {"supported": True, "left": total, "open": len(open_), "by": dict(where.most_common()),
            "ready": bool(ready and ready.is_set())}


def describe(net, proj, fn) -> str:
    """For the counterpart tool: the same function in the linked projects, with what's been done on it there."""
    if _platform(proj) not in _EXTRACT:
        return "Cross-platform pairs cover Xbox, GameCube, Wii, PS2, GBA and DS projects only."
    found = sorted(references(net, proj).get(fn["name"], ()), key=lambda r: not r[2])
    out = []
    for other_id, name, strong in found:
        other = net.store.one("SELECT * FROM projects WHERE id=?", other_id)
        row = net.store.one("SELECT * FROM functions WHERE project_id=? AND name=?", other_id, name)
        if other is None or row is None:
            continue
        source = row["matched_source"] if row["status"] == "matched" else row["best_source"]
        if row["status"] == "matched" and net.fork_slug(other["slug"]):
            _, fp, _ = net.forks.get(other["slug"])
            source = net.forks._current_source(fp, row) or source
        state = ("matched" if row["status"] == "matched" else
                 f"not matched; best attempt scores {row['best_score']}" if source else "nobody has written it yet")
        out += [f"## {_EXTRACT[_platform(other)][0]}: {name} in project {other['slug']} ({state}; "
                f"{'a sure pair' if strong else 'a guess from the functions around it: check it'})"]
        if source:
            out += ["```c", source.strip()[:SOURCE_CHARS * 2], "```"]
        for note in net.store.all("SELECT text FROM notes WHERE function_id=? ORDER BY id DESC LIMIT 3", row["id"]):
            out.append(f"note: {note['text'][:400]}")
    if not out:
        return f"No counterpart of {fn['name']} is known in another project."
    return "\n".join(out + ["", "Names, types and compilers differ between platforms. If one of these is clearly not "
                            "this function, say so with mark_pair(..., same=false)."])


def search(net, proj, query: str, limit: int = 8) -> str:
    """For the search_linked tool: functions of the linked projects whose matched C, strings, constants, struct fields
    or calls hold every word of the query. A function name of this project stands for its counterpart there."""
    words = [w.lower() for w in re.findall(r"[^\s,]+", query or "")][:8]
    if not words:
        raise NetworkError('give something to search for: a string, a constant or field offset (0x5c), a function '
                           'name, or words of the C')
    if _platform(proj) not in _EXTRACT:
        return "Cross-platform search covers Xbox, GameCube, Wii, PS2, GBA and DS projects only."
    refs = references(net, proj)
    others = _cache.get((id(net), proj["id"]), {}).get("functions", {})
    if not others:
        return "No other project is linked with this one (Settings, Linked projects)."
    mine = {here.lower(): {(r[0], r[1]) for r in found} for here, found in refs.items()}
    theirs_here = {(r[0], r[1]): here for here, found in refs.items() for r in found}
    hits, names = [], []
    for other_id, functions in others.items():
        other = net.store.one("SELECT * FROM projects WHERE id=?", other_id)
        if other is None:
            continue
        names.append(f"{other['slug']} ({_EXTRACT[_platform(other)][0]})")
        sources = _sources(net, other)
        for row in net.store.all("SELECT name, status FROM functions WHERE project_id=?", other_id):
            found = functions.get(row["name"])
            tokens, calls, shape = (found[1], found[2], found[4] if len(found) > 4 else {}) if found else ((), (), {})
            fields = [f"0x{int(k[2:]):x}" for k in shape if k.startswith("o:")]
            numbers = [f"0x{int(k[2:]):x} {k[2:]}" for k in shape if k.startswith("i:")]
            source = sources(row)
            text = " ".join([row["name"], source, *tokens, *calls, *fields, *numbers]).lower()
            count = 0
            for word in words:
                pair_of = {name for pid, name in mine.get(word, ()) if pid == other_id}  # my function -> theirs
                if word in text or pair_of & {row["name"], *calls}:
                    count += 1
            if count == len(words):
                hits.append((row["status"] != "matched", len(source), other, row["name"], source,
                             theirs_here.get((other_id, row["name"]))))
    hits.sort(key=lambda h: h[:2])
    if not hits:
        return f"Nothing in {', '.join(names)} holds all of: {' '.join(words)}. Try fewer words."
    out = [f"{len(hits)} function{'s' * (len(hits) != 1)} in the linked projects, matched first."]
    shown = 0
    for open_, _size, other, name, source, here in hits[:max(1, min(int(limit or 8), 20))]:
        out.append(f"## {_EXTRACT[_platform(other)][0]}: {name} in {other['slug']} "
                   f"({'not matched' if open_ else 'matched'})" + (f", paired with your {here}" if here else ""))
        if source and shown < 3:
            out += ["```c", source.strip()[:SOURCE_CHARS], "```"]
            shown += 1
    return "\n".join(out)


def _sources(net, proj):
    """row -> its C as it is now: matched, else the best attempt."""
    stored = {r["name"]: r for r in net.store.all(
        "SELECT name, matched_source, best_source, unit, meta, status FROM functions WHERE project_id=?", proj["id"])}
    fork = net.fork_slug(proj["slug"])

    def source(row) -> str:
        fn = stored[row["name"]]
        text = fn["matched_source"] if fn["status"] == "matched" else fn["best_source"]
        if not text and fork and fn["status"] == "matched":  # (matched in the files: the report found it)
            try:
                text = net.forks._current_source(net.forks.get(proj["slug"])[1], fn)
            except (NetworkError, OSError, ValueError):
                text = None
        return text or ""

    return source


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
            how = "they share text, constants or the shape of their code" if strong else "from the functions around it: check it is"
            return ["", f"### The same function on {_EXTRACT[_platform(other)][0]}, already matched: {name}",
                    f"Probably this function ({how}). Its logic is a better start than the machine draft. Names, "
                    "types, calling convention and platform code differ: use this project's names, and let the diff "
                    "decide.", "```c", source.strip()[:SOURCE_CHARS], "```"]
    except Exception:  # a reference is a help, never a reason a brief fails
        log.exception("cross-platform reference for %s failed", fn["name"])
    return []
