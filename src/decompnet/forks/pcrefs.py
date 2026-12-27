"""What a matched function of a PC or Xbox game refers to, against the original program itself.

objdiff, as decompdecomp runs it, doesn't compare what relocations point at: a function whose every instruction matches
could call another function, pass two arguments the wrong way round, or load another number or string, and count as
matched (one Xbox game "100% matched" had 60 such functions, ten with placeholder strings an agent never replaced). The
rebuild check (the project's tools/rebuild.py) fills relocations in and compares bytes, but takes the original's code
for a function that differs. So here each relocation of the compiled function is resolved as the rebuild does it, and
compared with the address the program has in that place.

The code's own bytes are compared too: objdiff compares instructions as it prints them, and passed a comparison with a
register for one with the memory it points at.

A name the project has no address for is right when it's one of the compiler's helpers, an import, or library code's
(set aside). One that stands for a function or variable of the game's own is nobody's: the C can't be linked.

A file may hold a copy of a function that is another file's (the compiler has to see its body to make the original's
calls): it's compared with the function it copies by what both refer to. One said 150 where the function has 4900.
"""

from __future__ import annotations

import importlib.util
import json
import re
import struct
import threading
from functools import lru_cache
from pathlib import Path

_TOOLS = Path(__file__).parents[1] / "consoles" / "pc" / "project_template" / "tools"
_NAMED = re.compile(r"\??_?(?:func|D)_([0-9A-F]{8})(?:@.*)?")
_READ = re.compile(rb"[\x20-\x7e\t\r\n]{2,}")
_HELPER = re.compile(r"_*(?:CI\w+|SEH_\w+|EH_\w+|ftol\w*|all(?:mul|div|rem|shl|shr|dvrm)|aull(?:div|rem|shr|dvrm)|chkstk|"
                     r"alloca_probe\w*|except_handler\d*|local_unwind\d*|security_\w+|RTC_\w+|fltused|tls_\w+|CxxFrameHandler\w*)")
_lock = threading.Lock()


@lru_cache(maxsize=1)
def _tool(name: str):
    spec = importlib.util.spec_from_file_location(f"decompnet_{name}", _TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lru_cache(maxsize=4)
def _program(config: str, _stamp: int, root: str):
    """(the program, each function's size by name, the functions that refer to each variable), for a project of one
    32-bit program; None for any other."""
    info = json.loads(Path(config).read_text(encoding="utf-8"))
    if info.get("modules") or info.get("machine") == "x64" or not info.get("exe") or not info.get("units"):
        return None
    rebuild = _tool("rebuild")
    made = rebuild.Program(info, (Path(root) / info["exe"]).read_bytes())
    if made.x64:
        return None
    users: dict[int, set[str]] = {}  # a variable's address -> the functions that refer to it
    for fn in (f for fns in info["units"].values() for f in fns):
        for _, kind, name, addend in fn.get("relocs", ()):
            if kind == rebuild.DIR32 and name and (m := _NAMED.fullmatch(name)):
                users.setdefault(int(m.group(1), 16) + addend, set()).add(fn["name"])
    refs: dict[str, set[int]] = {}  # a function -> the addresses its code holds, but those in itself
    for fn in (f for fns in info["units"].values() for f in fns):
        found = {at + r[3] for r in fn.get("relocs", ()) if r[2] and (at := _address(made, r[2])) is not None}
        refs[fn["name"]] = {at for at in found if not fn["addr"] <= at < fn["addr"] + fn["size"]}
    try:
        aside = set(json.loads(Path(config).with_name("set_aside.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        aside = set()
    units = {f["name"]: Path(unit).stem for unit, fns in info["units"].items() for f in fns}
    return made, {f["name"]: f["size"] for fns in info["units"].values() for f in fns}, users, refs, units, aside


def _address(game, name: str) -> int | None:
    if (at := game.address(name)) is None and (m := _NAMED.fullmatch(name)):
        return int(m.group(1), 16)  # a declaration of its own under C++'s decoration: the name still says which one
    return at


def _plain(name: str) -> str:
    """A name without its decoration: _ExQuery@20, __ExQuery and ?ExQuery@@YAHXZ are ExQuery."""
    return re.sub(r"@.*$", "", name.lstrip("?_@"))


def _of(root: Path):
    """The project's program, or None: not a project made from a 32-bit PC or Xbox game's copy."""
    configs = list((root / "config").glob("*/functions.json"))
    if len(configs) != 1:
        return None
    try:
        with _lock:
            return _program(str(configs[0]), configs[0].stat().st_mtime_ns, str(root))
    except (OSError, ValueError, KeyError, struct.error):
        return None


def _shown(data: bytes) -> str:
    text = _READ.match(data)
    if text and (text.end() == len(data) or data[text.end()] == 0):
        return '"' + text[0].decode("ascii").replace("\n", "\\n") + '"'
    return f"{struct.unpack('<f', data[:4])[0]!r} (0x{struct.unpack('<I', data[:4])[0]:08X})" if len(data) >= 4 else data.hex()


def _constant(section: dict, start: int) -> bytes:
    return bytes(section["data"][start:start + 48]) if section["data"] else b""


@lru_cache(maxsize=256)
def _conflicts(root: str, base: str, _stamps: tuple) -> dict[str, list[str]]:
    """function -> what it refers to that the game's code doesn't, for the functions of one object."""
    made = _of(Path(root))
    if made is None:
        return {}
    game, sizes, users, refs, units, aside = made
    rebuild = _tool("rebuild")
    sections, symbols = rebuild.read_coff(Path(base).read_bytes())
    named = {addr: name for name, addr in game.where.items()}
    out: dict[str, list[str]] = {}
    refs_at = {game.where[name] for name in units}
    copies: dict[str, str | None] = {}  # another unit's function this object has a copy of -> what's wrong with it
    for number, section in enumerate(sections, 1):
        if section["data"] is None or section["name"] == rebuild.EH_CODE:
            continue
        starts = sorted((s[1], s[0]) for s in symbols if s and s[2] == number and s[3] & rebuild.FUNCTION)
        for k, (start, name) in enumerate(starts):
            if name not in sizes or name in out:
                continue
            end = starts[k + 1][0] if k + 1 < len(starts) else section["size"]
            at, found, filled = game.where[name], [], set()
            code = game.read(at, end - start)
            for off, index, kind in section["relocs"]:
                if not start <= off < end or kind not in game.kinds():
                    continue
                symbol, value, where, _ = symbols[index]
                here = off - start
                filled.update(range(here, here + 4))
                if here + 4 > min(sizes[name], len(code)):
                    continue
                plus = game.inline(section["data"], off, kind)
                wanted = (game.inline(code, here, kind) + game.relative(at, here, kind)) & 0xFFFFFFFF
                address = _address(game, symbol) if where <= 0 else game.address(symbol)
                if where > 0 and symbol in sizes and units[symbol] != Path(base).stem and symbol not in copies:
                    copies[symbol] = _copy(game, rebuild, sections, symbols, symbol, refs, units, aside)
                if (why := copies.get(symbol)) and not any(why in line for line in found):
                    found.append(f"+0x{here:X}: this file's own copy of {symbol} isn't that function ({units[symbol]}): {why}")
                if address is not None:
                    yours = game.reached(address, kind, at, here) + plus & 0xFFFFFFFF
                    mine = symbol + (f"+0x{plus:X}" if plus else "")
                elif where == number and start <= value + plus < end:
                    yours, mine = at + value + plus - start, "another place in it"
                elif where > 0 and sections[where - 1]["name"].startswith((".bss", ".data")):
                    # a variable of its own (a static local): right only when no other code uses the game's
                    if not users.get(wanted, set()) - {name}:
                        continue
                    yours, mine = None, "a variable of its own (static), which the other functions that use the game's don't see"
                elif where > 0:
                    if rebuild._same_constant(game, sections[where - 1], symbols, where, value + plus, wanted):
                        continue
                    yours, mine = None, _shown(_constant(sections[where - 1], value + plus))
                else:
                    theirs = named.get(wanted)
                    if (theirs is None or theirs in aside or "_imp_" in symbol or _HELPER.fullmatch(symbol)
                            or _plain(theirs) == _plain(symbol)):
                        continue  # (no address to compare)
                    yours, mine = None, f"{symbol}, a name nothing defines"
                if yours != wanted:
                    theirs = named.get(wanted, f"D_{wanted:08X}")
                    held = "" if wanted in named else game.read(wanted, 48) or b""
                    found.append(f"+0x{here:X}: the original refers to {theirs}"
                                 + (f", which holds {_shown(held)}" if held else "") + f"; yours to {mine}")
            # the bytes themselves: objdiff takes `cmp edi, [ecx]` for `cmp edi, ecx`
            yours = section["data"][start:end].rstrip(rebuild.PADDING)[:sizes[name]]
            differ = next((k for k, (a, b) in enumerate(zip(yours, code)) if a != b and k not in filled), None)
            for off, at_ in _numbers(bytes(yours), set(named) & set(refs_at), filled) if differ is None else ():
                found.append(f"+0x{off:X}: the number 0x{at_:X} is where {named[at_]} is: write that function's name "
                             "(the same bytes here, and right wherever it's linked)")
            if differ is not None:
                found.append(f"+0x{differ:X}: the original's code is {code[differ:differ + 4].hex(' ')} there, yours "
                             f"{bytes(yours[differ:differ + 4]).hex(' ')}: another instruction, or the same on another "
                             "operand (a value for the address it is at)")
            out[name] = found
    return {name: found for name, found in out.items() if found}


def _numbers(code: bytes, functions: set[int], filled: set[int]) -> list[tuple[int, int]]:
    """(where, the function's address) of each number in the code that is one, and has no relocation: a callback stored
    as a plain number, which the project's analysis had taken for one too. Not a round one, which many are."""
    if not any(at.to_bytes(4, "little") in code for at in functions):
        return []
    import capstone

    reader = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
    reader.detail = True
    return [(ins.address + ins.imm_offset, at) for ins in reader.disasm(code, 0)
            if ins.imm_size == 4 and ins.imm_offset and ins.mnemonic in ("mov", "push", "and")
            and ins.address + ins.imm_offset not in filled and (at := int.from_bytes(
                ins.bytes[ins.imm_offset:ins.imm_offset + 4], "little")) in functions and at & 0xFFF]


def _copy(game, rebuild, sections: list, symbols: list, name: str, refs: dict, units: dict, aside: set) -> str | None:
    """What a file's own copy of another file's function refers to that the function doesn't, or leaves out; None when
    they agree. Only what they refer to: a copy is often compiled otherwise, its own calls inlined or not."""
    index = next(s for s in symbols if s and s[0] == name and s[2] > 0)
    section = sections[index[2] - 1]
    if section["data"] is None:
        return None
    starts = sorted(s[1] for s in symbols if s and s[2] == index[2] and s[3] & rebuild.FUNCTION)
    start, end = index[1], next((x for x in starts if x > index[1]), section["size"])
    theirs, named = refs.get(name, set()), {at: n for n, at in game.where.items()}
    called = {at: refs.get(named[at], set()) for at in theirs if named.get(at) in units}  # (its callees: inlined, maybe)
    seen, helper, game_starts = set(), False, {game.where[n] for n in units}
    for off, number, kind in section["relocs"]:
        if not start <= off < end or kind not in game.kinds():
            continue
        symbol, value, where, _ = symbols[number]
        plus = game.inline(section["data"], off, kind)
        if (at := _address(game, symbol)) is not None:
            at += plus
            inside = refs.get(named.get(at, ""), None)
            if at in theirs or any(at in more for more in called.values()):
                seen.add(at)
            elif at == game.where[name]:
                continue
            elif inside is not None and inside <= theirs and named[at] in units:
                seen |= inside | {at}  # (it calls what the function has inlined)
            else:
                return f"it refers to {symbol}{f'+0x{plus:X}' if plus else ''}, which the function doesn't"
        elif where > 0 and not sections[where - 1]["name"].startswith((".bss", ".data", ".text")):
            found = next((at for at in theirs if game.read(at, 1) and rebuild._same_constant(
                game, sections[where - 1], symbols, where, value + plus, at)), None)
            if found is None:
                return f"it has {_shown(_constant(sections[where - 1], value + plus))}, which the function doesn't"
            seen.add(found)
        elif where <= 0:
            helper = True
    for at in seen & game_starts:  # (called in one place, inlined in another)
        seen = seen | refs.get(named[at], set())
    for at in sorted(theirs - seen):
        if named.get(at) in units and (called.get(at) and called[at] <= seen or helper and named[at] in aside):
            continue  # (inlined here; or one of the compiler's helpers, by its own name)
        held = "" if at in named else game.read(at, 48) or b""
        return f"it leaves out {named.get(at, f'D_{at:08X}')}" + (f", which holds {_shown(held)}" if held else "")
    return None


def conflicts(root: Path, base: Path | None, symbol: str) -> list[str]:
    """What a function whose instructions match refers to that the original's doesn't, each in a line."""
    if base is None or not (root / "config").is_dir() or _of(root) is None:
        return []
    try:
        st = base.stat()
        config = next((root / "config").glob("*/functions.json")).stat().st_mtime_ns
        return _conflicts(str(root), str(base), (st.st_mtime_ns, st.st_size, config)).get(symbol, [])
    except (OSError, ValueError, IndexError, TypeError, struct.error):
        return []
