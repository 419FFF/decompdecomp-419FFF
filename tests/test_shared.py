"""A candidate that defines a variable the game's functions share, or writes an address as a number (rom/shared.py)."""

import struct

from decompnet.app.engine import RomNetwork
from decompnet.arch import arm
from decompnet.rom import shared
from decompnet.rom.symbols import SymbolTable

AT, COUNTER = 0x08001000, 0x03000010


def _object(symbol: str | None, own: bool = False) -> bytes:
    """`f`, an ARM function (ldr r0, [pc, #-4]; bx lr is left out) of one instruction and the word it loads: `symbol`'s
    address, defined in .bss when it's its `own`; None: the address as a plain number."""
    code = struct.pack("<II", 0xE51F0004, 0 if symbol else COUNTER)
    strings = b"\0f\0" + (symbol or "").encode() + b"\0"
    names = b"\0.text\0.bss\0.rel.text\0.symtab\0.strtab\0.shstrtab\0"
    symbols = bytes(16) + struct.pack("<IIIBBH", 1, 0, 8, 0x12, 0, 1)
    if symbol:
        symbols += struct.pack("<IIIBBH", 3, 0, 4 if own else 0, 0x11 if own else 0x10, 0, 2 if own else 0)
    rel = struct.pack("<II", 4, 2 << 8 | 2) if symbol else b""
    parts = [(".text", 1, 6, code, 0, 0, 0), (".bss", 8, 3, b"", 0, 0, 0), (".rel.text", 9, 0, rel, 4, 1, 8),
             (".symtab", 2, 0, symbols, 5, 1, 16), (".strtab", 3, 0, strings, 0, 0, 0), (".shstrtab", 3, 0, names, 0, 0, 0)]
    body, heads = b"", bytes(40)
    for name, kind, flags, held, link, info, entry in parts:
        heads += struct.pack("<IIIIIIIIII", names.index(b"\0" + name.encode() + b"\0") + 1, kind, flags, 0, 52 + len(body),
                             4 if kind == 8 else len(held), link, info, 4, entry)
        body += held + bytes(-len(held) % 4)
    return struct.pack("<16sHHIIIIIHHHHHH", b"\x7fELF\x01\x01\x01".ljust(16, b"\0"), 1, 40, 1, 0, 0, 52 + len(body), 0,
                       52, 0, 0, 40, 7, 6) + body + heads


def _link(obj):
    target = arm.ArmTarget("f", AT, struct.pack("<II", 0xE51F0004, COUNTER), False, [(4, arm.R_ARM_ABS32, COUNTER)])
    return arm.link(obj, "f", target, SymbolTable(), lambda *_: None)


def test_a_variable_of_its_own_is_refused_when_others_use_the_games():
    obj = _object("counter", own=True)
    linked = _link(obj)
    assert linked.exact and linked.placements == {".bss": {0: COUNTER}} and not linked.numbers
    assert shared.private(obj, linked.placements, lambda at: ("D_03000010", [])) == []
    line, = shared.private(obj, linked.placements, lambda at: ("D_03000010", ["g", "h"]))
    assert "`counter` is a variable of your own" in line and "D_03000010, which g and 1 more use too" in line


def test_the_games_variable_by_name_is_right():
    obj = _object("D_03000010")
    linked = _link(obj)
    assert linked.exact and not linked.numbers
    assert shared.private(obj, linked.placements, lambda at: ("D_03000010", ["g"])) == []


def test_an_address_written_as_a_number_is_told():
    linked = _link(_object(None))
    assert linked.exact and linked.numbers == [COUNTER]  # (the export of a finished game takes it; the judge doesn't)


def test_the_judge_refuses_both(monkeypatch):
    judge = RomNetwork.__new__(RomNetwork)
    target = arm.ArmTarget("f", AT, struct.pack("<II", 0xE51F0004, COUNTER), False, [(4, arm.R_ARM_ABS32, COUNTER)])
    console = type("Console", (), {"link_function": staticmethod(arm.link)})
    for name, does in {"is_rom": lambda proj: True, "console": lambda proj: console, "_rom_target": lambda fn: target,
                       "symbols": lambda pid: SymbolTable(), "reader": lambda proj, fn: lambda *_: None,
                       "_users": lambda proj, fn, at: ("D_03000010", ["g"])}.items():
        monkeypatch.setattr(judge, name, does, raising=False)
    asked = [judge._evaluate({"name": "f"}, {"id": 1}, _object(*how))[1:] for how in (("D_03000010",), ("counter", True), (None,))]
    assert asked[0] == (True, []) and not asked[1][0] and not asked[2][0]
    assert "variable of your own" in asked[1][1][0] and "0x03000010 is written as a number" in asked[2][1][0]
