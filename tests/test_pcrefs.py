"""A PC or Xbox function that matches but refers to something else than the game's (forks/pcrefs.py)."""

import json
import struct

import pytest

from decompnet.forks import objdiff, pcrefs

BASE, CODE, DATA = 0x400000, 0x1000, 0x2000
CALL, PUSH, RET = b"\xe8", b"\x68", b"\xc3"
ONE, TWO = BASE + CODE + 0x40, BASE + CODE + 0x50
TEXT, NUMBER = BASE + DATA, BASE + DATA + 0x10
SIZE = 16


def _game() -> bytes:
    """A program of two sections; its function pushes a text and a number's address, then calls func_00401040."""
    at = BASE + CODE
    code = PUSH + struct.pack("<I", TEXT) + PUSH + struct.pack("<I", NUMBER) + CALL + struct.pack("<i", ONE - (at + 15)) + RET
    data = b"bwav".ljust(16, b"\0") + struct.pack("<f", 0.25)
    head = bytearray(0x200)
    struct.pack_into("<I", head, 0x3C, 0x40)
    struct.pack_into("<IHHIIIHH", head, 0x40, 0x4550, 0x14C, 2, 0, 0, 0, 0xE0, 0)
    struct.pack_into("<H", head, 0x58, 0x10B)
    struct.pack_into("<I", head, 0x58 + 28, BASE)
    for i, (name, va, raw) in enumerate(((b".text", CODE, 0x200), (b".rdata", DATA, 0x400))):
        struct.pack_into("<8sIIII", head, 0x58 + 0xE0 + 40 * i, name, 0x200, va, 0x200, raw)
    return bytes(head) + code.ljust(0x200, b"\xcc") + data.ljust(0x200, b"\0")


def _object(refs: list[tuple[str, int]], constants: bytes = b"") -> bytes:
    """The same function compiled: what it pushes, pushes and calls, by symbol (section 2: its own constant)."""
    code = PUSH + bytes(4) + PUSH + bytes(4) + CALL + bytes(4) + RET
    names = [("_func_00401000", 0, 1, 0x20)] + [(n, 0, sec, 0) for n, sec in refs]
    strings, table = bytearray(4), b""
    for name, value, section, kind in names:
        table += struct.pack("<IIIhHBB", 0, len(strings), value, section, kind, 2, 0)
        strings += name.encode() + b"\0"
    struct.pack_into("<I", strings, 0, len(strings))
    relocs = b"".join(struct.pack("<IIH", off, i + 1, kind) for i, (off, kind) in enumerate(((1, 6), (6, 6), (11, 20))))
    at = 20 + 80
    heads = struct.pack("<8sIIIIIIHHI", b".text", 0, 0, len(code), at, at + len(code), 0, 3, 0, 0x60000020)
    heads += struct.pack("<8sIIIIIIHHI", b".rdata", 0, 0, len(constants), at + len(code) + 30, 0, 0, 0, 0, 0x40000040)
    body = code + relocs + constants
    return struct.pack("<HHIIIHH", 0x14C, 2, 0, at + len(body), len(names), 0, 0) + heads + body + table + bytes(strings)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "orig").mkdir()
    (tmp_path / "config" / "v").mkdir(parents=True)
    (tmp_path / "orig" / "game.exe").write_bytes(_game())
    (tmp_path / "config" / "v" / "functions.json").write_text(json.dumps({"exe": "orig/game.exe", "units": {"text_00401000": [
        {"name": f"_func_{a:08X}", "addr": a, "size": SIZE, "relocs": []} for a in (BASE + CODE, ONE, TWO)]}}))
    return tmp_path


def _found(project, refs, constants=b""):
    base = project / "base.obj"
    base.write_bytes(_object(refs, constants))
    return pcrefs.conflicts(project, base, "_func_00401000")


D_TEXT, D_NUMBER, CALLEE = ("_D_00402000", 0), ("_D_00402010", 0), ("_func_00401040", 0)


def test_the_same_references_are_no_conflict(project):
    assert _found(project, [D_TEXT, D_NUMBER, CALLEE]) == []
    assert _found(project, [("text", 2), D_NUMBER, CALLEE], b"bwav\0") == []


def test_another_function_called(project):
    assert _found(project, [D_TEXT, D_NUMBER, ("_func_00401050", 0)]) == [
        "+0xB: the original refers to _func_00401040; yours to _func_00401050"]


def test_a_function_named_by_another_declaration(project):
    assert _found(project, [D_TEXT, D_NUMBER, ("?_func_00401040@@YAXH@Z", 0)]) == []
    found = _found(project, [D_TEXT, D_NUMBER, ("?_func_00401050@@YAXH@Z", 0)])
    assert len(found) == 1 and "_func_00401040" in found[0]


def test_arguments_that_changed_places(project):
    found = _found(project, [D_NUMBER, D_TEXT, CALLEE])
    assert [f[:4] for f in found] == ["+0x1", "+0x6"]


def test_another_text(project):
    found = _found(project, [("text", 2), D_NUMBER, CALLEE], b"banr\0")
    assert found == ['+0x1: the original refers to D_00402000, which holds "bwav"; yours to "banr"']


def test_a_name_without_an_address_has_no_verdict(project):
    assert _found(project, [D_TEXT, D_NUMBER, ("__chkstk", 0)]) == []
    assert _found(project, [D_TEXT, D_NUMBER, ("?__imp__Free@@3P6GX?1??func_00401050@@YGXXZ@ZA", 0)]) == []


def test_other_projects_have_no_verdict(tmp_path):
    base = tmp_path / "base.obj"
    base.write_bytes(_object([D_TEXT, D_NUMBER, ("_func_00401050", 0)]))
    assert pcrefs.conflicts(tmp_path, base, "_func_00401000") == [] == pcrefs.conflicts(tmp_path, None, "f")


def test_the_diff_and_the_progress_report_dont_count_it(monkeypatch, project):
    base, target = project / "base.obj", project / "target.obj"
    base.write_bytes(_object([D_TEXT, D_NUMBER, ("_func_00401050", 0)]))
    target.write_bytes(_object([D_TEXT, D_NUMBER, CALLEE]))
    side = {"symbols": [{"name": "_func_00401000", "kind": "SYMBOL_FUNCTION", "size": "16", "match_percent": 100.0,
                         "instructions": [{"instruction": {"formatted": "ret", "size": 16}}]}]}
    monkeypatch.setattr(objdiff, "_run", lambda *args, **kwargs: json.dumps({"left": side, "right": side}))
    d = objdiff.diff(target, base, "_func_00401000", cwd=project)
    assert not d.matched and d.unit_scores["_func_00401000"] < 100 and "_func_00401040" in d.literals_note()
    (project / "objdiff.json").write_text(json.dumps(
        {"units": [{"name": "u", "target_path": "target.obj", "base_path": "base.obj"}]}))
    measures = {"matched_functions": 1, "total_functions": 1, "matched_code": "16", "total_code": "16"}
    rep = {"measures": dict(measures), "units": [{"name": "u", "measures": dict(measures), "functions": [
        {"name": "_func_00401000", "size": "16", "fuzzy_match_percent": 100.0}]}]}
    assert objdiff.subtract_conflicts(project, rep)["measures"]["matched_functions"] == 0


def test_zero_is_not_the_same_as_any_number(project):
    found = _found(project, [D_TEXT, ("__real@00000000", 2), CALLEE], bytes(4))
    assert len(found) == 1 and "0.25" in found[0]
    assert _found(project, [D_TEXT, ("__real@3e800000", 2), CALLEE], struct.pack("<f", 0.25)) == []


def test_the_start_of_a_text_is_not_the_text(project):
    assert len(_found(project, [("??_C@_02ABC@bw?$AA@", 2), D_NUMBER, CALLEE], b"bw\0")) == 1
    assert _found(project, [("??_C@_04ABC@bwav?$AA@", 2), D_NUMBER, CALLEE], b"bwav\0\0\0\0") == []


def test_code_that_only_reads_the_same_is_told_apart(project):
    base = project / "base.obj"
    made = bytearray(_object([D_TEXT, D_NUMBER, CALLEE]))
    made[made.index(RET, 100 + 15)] = 0xCB  # retf
    base.write_bytes(made)
    found = pcrefs.conflicts(project, base, "_func_00401000")
    assert len(found) == 1 and found[0].startswith("+0xF: the original's code is c3")


def test_a_made_up_name_for_the_games_own_function(project):
    refs = [D_TEXT, D_NUMBER, ("?get_count@@YAHPAI@Z", 0)]
    assert _found(project, refs) == [
        "+0xB: the original refers to _func_00401040; yours to ?get_count@@YAHPAI@Z, a name nothing defines"]
    (project / "config" / "v" / "set_aside.json").write_text('{"_func_00401040": "library code"}')
    pcrefs._program.cache_clear()
    pcrefs._conflicts.cache_clear()
    assert _found(project, refs) == []  # (the C library's, by the name it has there)


def test_a_functions_address_written_as_a_number():
    store = b"\x25" + struct.pack("<I", 0x8F620) + b"\xa3" + struct.pack("<I", 0x33116C) + RET  # and eax, n; mov [d], eax
    assert pcrefs._numbers(store, {0x8F620}, set()) == [(1, 0x8F620)]
    assert pcrefs._numbers(store, {0x8F620}, {1, 2, 3, 4}) == []  # (it has its relocation)
    assert pcrefs._numbers(store, {0x33116C}, set()) == []  # (where it's stored, not what)
    assert pcrefs._numbers(b"\x68" + struct.pack("<I", 0x110000), {0x110000}, set()) == []  # (as round as a constant)


@pytest.mark.parametrize("calls, number, said", [
    (["_func_00401040"], 4900.0, None), (["_func_00401040"], 150.0, "it has 150.0"),
    (["_func_00401050"], 4900.0, "it leaves out _func_00401040"), ([], 4900.0, "it leaves out _func_00401040")])
def test_a_files_own_copy_of_a_function_says_what_the_function_does(project, calls, number, said):
    """A copy of _func_00401000 beside its caller, which a static's register arguments need."""
    exe = project / "orig" / "game.exe"
    exe.write_bytes(exe.read_bytes().replace(struct.pack("<f", 0.25), struct.pack("<f", 4900.0)))
    pcrefs._program.cache_clear()
    game, _, _, refs, units, aside = pcrefs._of(project)
    refs = {**refs, "_func_00401000": {ONE, NUMBER}}
    code = PUSH + bytes(4) + (CALL + bytes(4)) * len(calls) + RET
    names = [("_func_00401000", 0, 1, 0x20), ("__real@", 0, 2, 0), *((c, 0, 0, 0x20) for c in calls)]
    sections = [{"name": ".text", "size": len(code), "data": code,
                 "relocs": [(1, 1, 6), *((6 + 5 * i, 2 + i, 20) for i in range(len(calls)))]},
                {"name": ".rdata", "size": 4, "data": struct.pack("<f", number), "relocs": []}]
    why = pcrefs._copy(game, pcrefs._tool("rebuild"), sections, names, "_func_00401000", refs, units, aside)
    assert why is None if said is None else why.startswith(said)
