"""What a matched function of a GameCube, Wii or DS game refers to, against the original's.

objdiff, as decompdecomp runs it, doesn't compare what relocations point at, so a function that calls another function
than the game's, or reads another variable, counted as matched. Here each reference of both objects is resolved to an
address (by the project's symbols.txt, or the address in an automatic name), and compared:

- a named thing must be at the original's address;
- data the C defines itself must hold what the program has there. A variable of its own (a static) is right only when no
  other function of the game uses the original's: they'd not see what this one writes;
- a name nothing defines isn't the original's.

Where either side can't be resolved there is no verdict.
"""

from __future__ import annotations

import json
import re
import struct
import threading
from bisect import bisect_left, bisect_right
from functools import cached_property, lru_cache
from pathlib import Path

PPC, ARM = 20, 40
_RELA, _REL, _SYMTAB, _NOBITS = 4, 9, 2, 8
_OBJECT, _FUNC, _SECTION = 1, 2, 3
_UNDEF, _ABS, _COMMON = 0, 0xFFF1, 0xFFF2
_WRITE = 1
_NAMED = re.compile(r"(?:\w*_)?([0-9A-Fa-f]{8})(?:\.\w+)?")
_TEXT = re.compile(rb"[\x20-\x7e\t\r\n]{2,}\0")
_GENERATED = re.compile(r"@\d+|\.?L[A-Z]*\d+|\$\w*|\.\.\..*|\.\w+|")  # (the compiler's own names, and a section's)
_DTK = re.compile(r"(?m)^(\S+) = (\.?\w+):0x([0-9A-Fa-f]+);")
_DSD = re.compile(r"(?m)^(\S+) .*?\baddr:0x([0-9a-fA-F]+)")
# the PC bias ARM's branches carry as their addend (objdiff.PC_BIAS), by relocation type: PC24, CALL, JUMP24, THM_CALL
_BIAS = {1: 8, 28: 8, 29: 8, 10: 4, 30: 4}
# Names without an address here that are right all the same, or can't be told: the compiler's helpers (_savegpr_14,
# __adddf3, _ull_mod) and the C library's, which a project often hasn't named
_KNOWN = re.compile(r"_\w+|(?:mem|str|wcs)[a-z]+|v?s?n?printf|[a-z]?scanf|(?:sin|cos|tan|asin|acos|atan|atan2|sqrt|pow|exp|log|"
                    r"log10|floor|ceil|fmod|fabs|ldexp|frexp|modf)[fl]?|abs|labs|rand|srand|qsort|bsearch|malloc|free|calloc|"
                    r"realloc|atoi|atof|atol|setjmp|longjmp|abort|exit|toupper|tolower|is[a-z]+")
_HIGH = {5, 6}  # R_PPC_ADDR16_HI, _HA: the half of an address whose other half says the same
# What a PowerPC load or store moves, by its opcode
_WIDTH = {32: 4, 33: 4, 36: 4, 37: 4, 34: 1, 35: 1, 38: 1, 39: 1, 40: 2, 41: 2, 42: 2, 43: 2, 44: 2, 45: 2, 48: 4, 49: 4,
          50: 8, 51: 8, 52: 4, 53: 4, 54: 8, 55: 8}
_lock = threading.Lock()


class Object:
    """A 32-bit ELF object: its functions, each with what it refers to."""

    def __init__(self, data: bytes):
        if data[:5] != b"\x7fELF\x01" or data[5] not in (1, 2):
            raise ValueError("not a 32-bit ELF object")
        e = self.e = "<" if data[5] == 1 else ">"
        head = struct.unpack_from(e + "HHIIIIIHHHHHH", data, 16)
        self.data, self.machine = data, head[1]
        self.sections = [struct.unpack_from(e + "IIIIIIIIII", data, head[5] + 40 * i) for i in range(head[11])]
        self.shnames = self.sections[head[12]][4]
        table = next(s for s in self.sections if s[1] == _SYMTAB)
        self.strings = self.sections[table[6]][4]
        self.symbols = list(struct.iter_unpack(e + "IIIBBH", data[table[4]:table[4] + table[5] // 16 * 16]))
        self.spans: dict[int, list[tuple[int, int, str]]] = {}  # section -> its functions: (start, size, name)
        self.named: dict[int, list[tuple[int, int, str]]] = {}  # section -> the data in it that has a name
        for name, value, size, info, _, section in self.symbols:
            kind = info & 15
            if section in (_UNDEF, _ABS, _COMMON) or section >= len(self.sections):
                continue
            if kind == _FUNC and size:
                self.spans.setdefault(section, []).append((value & ~1 if self.machine == ARM else value, size, self.text(name)))
            elif kind in (0, _OBJECT) and (label := self.text(name)) and not (label[0] == "$" and self.machine == ARM):
                self.named.setdefault(section, []).append((value, size, label))
        for found in (*self.spans.values(), *self.named.values()):
            found.sort()
        self.relocs: dict[int, list[tuple[int, int, int, int]]] = {}  # section -> (offset, symbol, type, addend)
        for s in self.sections:
            if s[1] in (_RELA, _REL) and s[7] < len(self.sections):
                raw = data[s[4]:s[4] + s[5]]
                if s[1] == _RELA:
                    found = [(o, i >> 8, i & 255, a) for o, i, a in struct.iter_unpack(e + "IIi", raw)]
                else:
                    found = [(o, i >> 8, i & 255, self._inline(s[7], o, i & 255)) for o, i in struct.iter_unpack(e + "II", raw)]
                self.relocs.setdefault(s[7], []).extend(found)
        for found in self.relocs.values():
            found.sort()
        self.used: dict[int, list[int]] = {}  # section -> the places in it the code and data refer to
        for number, found in self.relocs.items():
            for _, symbol, kind, addend in found:
                _, value, _, _, _, section = self.symbols[symbol]
                self.used.setdefault(section, []).append(value + addend + (_BIAS.get(kind, 0) if self.machine == ARM else 0))
        for section, places in self.used.items():
            self.used[section] = sorted(set(places))
        self.functions = {name: (section, start, size) for section, spans in self.spans.items() for start, size, name in spans}

    def _inline(self, section: int, offset: int, kind: int) -> int:
        """A REL relocation's addend: what the word it changes holds."""
        at = self.sections[section][4] + offset
        if kind == 2:  # ABS32
            return struct.unpack_from(self.e + "i", self.data, at)[0]
        return -_BIAS.get(kind, 0)

    def text(self, offset: int) -> str:
        at = self.strings + offset
        return self.data[at:self.data.index(b"\0", at)].decode("latin-1")

    def section_name(self, number: int) -> str:
        at = self.shnames + self.sections[number][0]
        return self.data[at:self.data.index(b"\0", at)].decode("latin-1")

    def refers(self, name: str) -> list[tuple[int, int, int, int]]:
        """(offset in it, symbol, type, addend) of a function's references, in order."""
        section, start, size = self.functions[name]
        found = self.relocs.get(section, [])
        lo, hi = bisect_left(found, (start,)), bisect_left(found, (start + size,))
        return [(o - start, s, t, a) for o, s, t, a in found[lo:hi]]

    def datum(self, section: int, offset: int) -> tuple[str, int, int]:
        """(its name, where it starts, where it ends) of the data at `offset`; its name is "" when it has none."""
        spans = self.named.get(section, [])
        k = bisect_right(spans, (offset, 1 << 40, "")) - 1
        end = spans[k + 1][0] if k + 1 < len(spans) else self.sections[section][5]
        if k < 0:
            return "", offset, end
        start, size, name = spans[k]
        if size and offset >= start + size:  # (past it: what's there has no name)
            return "", offset, end
        return name, start, start + size if size else end


class Project:
    """The original program: where each name is, its bytes, and which functions use each address."""

    def __init__(self, root: Path):
        self.where: dict[str, set[int]] = {}
        for listed in sorted((root / "config").rglob("symbols.txt")):
            text = listed.read_text(encoding="utf-8", errors="replace")
            dtk = _DTK.findall(text)
            for name, at in ([(n, a) for n, _, a in dtk] if dtk else _DSD.findall(text)):
                self.where.setdefault(name, set()).add(int(at, 16))
        self.starts = sorted({a for places in self.where.values() for a in places})
        self.names = {a: name for name, places in self.where.items() for a in places}
        self.parts = _program(root)
        self.root = root

    @cached_property
    def users(self) -> dict[int, set[str]]:
        """Where each variable starts -> the functions that refer to it, over all the original's objects: read when a C
        file defines a variable of its own."""
        out: dict[int, set[str]] = {}
        try:
            units = json.loads((self.root / "objdiff.json").read_text(encoding="utf-8")).get("units", [])
        except (OSError, ValueError):
            units = []
        for path in dict.fromkeys(u["target_path"] for u in units if u.get("target_path")):
            if (obj := read(self.root / path)) is None:
                continue
            for fn in obj.functions:
                for _, symbol, kind, addend in obj.refers(fn):
                    if (at := self.address(obj, symbol, kind, addend)) is not None:
                        out.setdefault(self.thing(at), set()).add(fn)
        return out

    def named(self, name: str) -> int | None:
        """The address of a name, when it's only one."""
        if len(places := self.where.get(name, ())) == 1:
            return next(iter(places))
        m = _NAMED.fullmatch(name)  # (func_02001234, lbl_80123456, a file's own `state_80123456`)
        return int(m.group(1), 16) if m else None

    def address(self, obj: Object, symbol: int, kind: int, addend: int) -> int | None:
        name, value, _, _, _, section = obj.symbols[symbol]
        addend += _BIAS.get(kind, 0) if obj.machine == ARM else 0
        if (label := obj.text(name)) and (at := self.named(label)) is not None:
            return at + addend
        if section in (_UNDEF, _ABS, _COMMON) or section >= len(obj.sections):
            return None
        label, start, _ = obj.datum(section, value + addend)
        if label and (at := self.named(label)) is not None:
            return at + value + addend - start
        return None

    def thing(self, at: int) -> int:
        """Where what's at `at` starts."""
        k = bisect_right(self.starts, at) - 1
        return self.starts[k] if k >= 0 else at

    def show(self, at: int) -> str:
        start = self.thing(at)
        return self.names.get(start, f"0x{at:08X}") + (f"+0x{at - start:X}" if at != start else "")

    def inside(self, at: int) -> bool:
        """Whether the address is somewhere in the game's own memory."""
        return bool(self.starts) and self.starts[0] <= at <= self.starts[-1] + 0x10000

    def read(self, at: int, size: int) -> bytes | None:
        for lo, data in self.parts:
            if lo <= at < lo + len(data):
                return data[at - lo:at - lo + size]
        return None


def _program(root: Path) -> list[tuple[int, bytes]]:
    """The program's initialized parts: (address, bytes). A DS game's overlays share addresses: its main program only."""
    for dol in sorted((root / "orig").glob("*/sys/main.dol")):
        data = dol.read_bytes()
        head = struct.unpack_from(">54I", data, 0)
        return [(head[18 + i], data[head[i]:head[i] + head[36 + i]]) for i in range(18) if head[36 + i]]
    for arm9 in sorted((root / "extract").glob("*/arm9/arm9.bin")):
        return [(0x02000000, arm9.read_bytes())]
    return []


@lru_cache(maxsize=16)
def _read(path: str, _mtime: int, _size: int) -> Object | None:
    try:
        return Object(Path(path).read_bytes())
    except (OSError, ValueError, IndexError, StopIteration, struct.error):
        return None


def read(path: Path | None) -> Object | None:
    try:
        st = path.stat()
    except (OSError, AttributeError):
        return None
    return _read(str(path), st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=4)
def _project(root: str, _stamps: tuple) -> Project:
    return Project(Path(root))


def project(root: Path) -> Project | None:
    lists = sorted((root / "config").rglob("symbols.txt"))
    if not lists:
        return None
    stamps = tuple(p.stat().st_mtime_ns for p in (*lists, root / "objdiff.json") if p.exists())
    with _lock:
        return _project(str(root), stamps)


def _text(data: bytes, number: bool = False) -> str:
    if not number and (shown := _TEXT.match(data + b"\0")):
        return '"' + shown[0][:-1][:60].decode("ascii").replace("\n", "\\n") + '"'
    if len(data) in (4, 8):
        value = struct.unpack(">f" if len(data) == 4 else ">d", data)[0]
        return f"{data.hex().upper()} ({value!r} as a number)" if 1e-6 < abs(value) < 1e9 else data.hex().upper()
    return data[:16].hex(" ")


def _own(game: Project, obj: Object, symbol: int, addend: int, kind: int, wanted: int, fn: str, word: int) -> str | None:
    """What's wrong with data the C defines itself where the original refers to `wanted`; None: nothing. `word`: the
    instruction that refers to it."""
    name, value, _, info, _, section = obj.symbols[symbol]
    at = value + addend + (_BIAS.get(kind, 0) if obj.machine == ARM else 0)
    head = obj.sections[section]
    label, start, end = obj.datum(section, at)
    if head[2] & _WRITE and label and not _GENERATED.fullmatch(label):
        others = game.users.get(game.thing(wanted), set()) - {fn}
        if others:
            return (f"{label}, a variable of its own (static): {sorted(others)[0]} uses the game's too, and wouldn't "
                    "see what this function writes")
        return None
    if head[1] == _NOBITS or not at <= end or obj.machine == PPC and kind in _HIGH:
        return None
    # how much of it is this datum: up to the next place anything refers to, what the instruction loads, a text's end
    places = obj.used.get(section, [])
    k = bisect_right(places, at)
    end = min(end, places[k] if k < len(places) else end)
    mine = obj.data[head[4] + at:head[4] + end]
    if obj.machine == PPC and (width := _WIDTH.get(word >> 26)):
        mine = mine[:width]
    elif shown := _TEXT.match(mine):
        mine = shown[0]
    else:  # (what aligns the next one isn't part of it)
        mine = mine.rstrip(b"\0").ljust(min(4, len(mine)), b"\0")
    relocated = obj.relocs.get(section, [])
    if any(at <= o < at + len(mine) for o, *_ in relocated[bisect_left(relocated, (at,)):][:1]):
        return None  # (a table of addresses, a switch's: its entries are in the function itself)
    theirs = game.read(wanted, len(mine))
    if not mine or theirs is None or theirs == mine:
        return None
    number = obj.machine == PPC and word >> 26 in _WIDTH
    return f"{_text(mine, number)}, where the original has {_text(theirs, number)}"


def _same(a: Object, x: tuple[int, int, int], b: Object, y: tuple[int, int, int]) -> bool:
    """Whether two references name the same thing, as nearly all of a right function do."""
    one, two = a.symbols[x[0]], b.symbols[y[0]]
    return bool(one[0]) and two[5] == _UNDEF and x[1:] == y[1:] and a.text(one[0]) == b.text(two[0])


@lru_cache(maxsize=16384)
def _conflicts(root: str, target: str, base: str, symbol: str, _stamps: tuple) -> tuple[str, ...]:
    theirs, yours, game = read(Path(target)), read(Path(base)), project(Path(root))
    if theirs is None or yours is None or game is None or theirs.machine not in (PPC, ARM):
        return ()
    if symbol not in theirs.functions or symbol not in yours.functions:
        return ()
    step = ~3 if theirs.machine == PPC else ~1  # (a 16-bit half of a PowerPC instruction, by either end)
    a = {o & step: (s, k, d) for o, s, k, d in theirs.refers(symbol)}
    b = {o & step: (s, k, d) for o, s, k, d in yours.refers(symbol)}
    found = []
    for off in sorted(a):
        if off in b and _same(theirs, a[off], yours, b[off]):
            continue
        wanted = game.address(theirs, *a[off])
        if wanted is None:
            continue
        there = f"+0x{off:X}: the original refers to {game.show(wanted)}"
        if off not in b:
            found.append(f"{there}, yours holds a plain number")
            continue
        s, kind, addend = b[off]
        name = yours.text(yours.symbols[s][0])
        got = game.address(yours, s, kind, addend)
        if got is not None and name not in game.where and not game.inside(got):
            # (func_00313ED8: another version's, or another console's)
            found.append(f"{there}; yours to {name}, which this game doesn't have")
        elif got is not None:
            if got != wanted:
                found.append(f"{there}; yours to {game.show(got)}")
        elif (section := yours.symbols[s][5]) in (_UNDEF, _COMMON):
            if not _KNOWN.fullmatch(name):
                found.append(f"{there}; yours to {name}, a name nothing defines")
        elif section < len(yours.sections) and not yours.sections[section][2] & 4:  # (not code)
            fs, start, _ = yours.functions[symbol]
            word = struct.unpack_from(yours.e + "I", yours.data, yours.sections[fs][4] + start + (off & ~3))[0]
            if (why := _own(game, yours, s, addend, kind, wanted, symbol, word)) is not None:
                found.append(f"{there}; yours to {why}")
    return tuple(found)


def conflicts(root: Path, target: Path | None, base: Path | None, symbol: str) -> list[str]:
    """What a function whose instructions match refers to that the original's doesn't, each in a line."""
    try:
        if target is None or base is None or not (root / "config").is_dir():
            return []
        with target.open("rb") as f:
            if f.read(4) != b"\x7fELF":
                return []
        t, b = target.stat(), base.stat()
        lists = tuple(p.stat().st_mtime_ns for p in sorted((root / "config").rglob("symbols.txt")))
        return list(_conflicts(str(root), str(target), str(base), symbol,
                               (t.st_mtime_ns, t.st_size, b.st_mtime_ns, b.st_size, lists)))
    except (OSError, ValueError, IndexError, KeyError, struct.error):
        return []
