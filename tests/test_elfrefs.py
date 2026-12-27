"""A GameCube or DS function that matches but refers to something else than the game's (forks/elfrefs.py)."""

import json
import struct

import pytest

from decompnet.app import prodg
from decompnet.forks import elfrefs, objdiff

REL24, HA, LO, SDA21 = 10, 6, 4, 109
LFS = 48 << 26
CONSTANTS, PLACES = 0x80004000, {"fn_80003100": 0x80003100, "fn_80003200": 0x80003200, "fn_80003300": 0x80003300,
                                 "lbl_80004000": 0x80004000, "lbl_80004010": 0x80004010, "lbl_80005000": 0x80005000}


def _object(refs, data=b"", variable=None) -> bytes:
    """fn_80003100, of one instruction (a load) for each of `refs`: (symbol, type, addend), None for no reference. `data`:
    its .rodata, that a symbol "" stands for; `variable`: the name of a variable of its own."""
    code = struct.pack(">I", LFS) * len(refs)
    names = ["fn_80003100", *dict.fromkeys(r[0] for r in refs if r and r[0] and r[0] != variable), *([variable] if variable else [])]
    strings, symbols = b"\0", bytes(16) + struct.pack(">IIIBBH", 0, 0, 0, 3, 0, 2)
    for name in names:
        held = (0, len(code), 0x12, 0, 1) if name == names[0] else (0, 4, 0x01, 0, 3) if name == variable else (0, 0, 0x10, 0, 0)
        symbols += struct.pack(">IIIBBH", len(strings), *held)
        strings += name.encode() + b"\0"
    rela = b"".join(struct.pack(">IIi", 4 * i + (2 if r[1] in (HA, LO) else 0), (names.index(r[0]) + 2 if r[0] else 1) << 8 | r[1], r[2])
                    for i, r in enumerate(refs) if r)
    parts = [(1, 6, code, 0, 0, 0), (1, 2, data, 0, 0, 0), (8, 3, b"", 0, 0, 0), (4, 0, rela, 5, 1, 12),
             (2, 0, symbols, 6, 2, 16), (3, 0, strings, 0, 0, 0)]
    body, heads = b"", bytes(40)
    for kind, flags, held, link, info, entry in parts:
        heads += struct.pack(">IIIIIIIIII", 0, kind, flags, 0, 52 + len(body), len(held), link, info, 4, entry)
        body += held + bytes(-len(held) % 4)
    return struct.pack(">16sHHIIIIIHHHHHH", b"\x7fELF\x01\x02\x01".ljust(16, b"\0"), 1, 20, 1, 0, 0, 52 + len(body), 0,
                       52, 0, 0, 40, 7, 6) + body + heads


@pytest.fixture
def project(tmp_path):
    for folder in ("config/G", "orig/G/sys", "build"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "config/G/symbols.txt").write_text("".join(f"{n} = .text:0x{a:08X}; // x\n" for n, a in PLACES.items()))
    data = b"moving%d".ljust(16, b"\0") + struct.pack(">f", 600.0)
    head = [0] * 54
    head[0], head[18], head[36] = 0x100, CONSTANTS, len(data)
    (tmp_path / "orig/G/sys/main.dol").write_bytes(struct.pack(">54I", *head).ljust(0x100, b"\0") + data)
    (tmp_path / "objdiff.json").write_text(json.dumps({"units": [{"name": "u", "target_path": "build/t.o", "base_path": "build/b.o"}]}))
    return tmp_path


def _found(project, theirs, yours, **own):
    (project / "build/t.o").write_bytes(_object(theirs))
    (project / "build/b.o").write_bytes(_object(yours, **own))
    return elfrefs.conflicts(project, project / "build/t.o", project / "build/b.o", "fn_80003100")


def test_the_same_references_are_no_conflict(project):
    refs = [("fn_80003200", REL24, 0), ("lbl_80004010", HA, 0), ("lbl_80004010", LO, 0)]
    assert _found(project, refs, refs) == []
    assert _found(project, refs, [("fn_80003200", REL24, 0), ("lbl_80004000", HA, 16), ("lbl_80004000", LO, 16)]) == []


@pytest.mark.parametrize("theirs, yours, said", [
    ("fn_80003200", "fn_80003300", "yours to fn_80003300"),
    ("fn_80003200", "func_00262CF0", "which this game doesn't have"),  # (the Xbox version's)
    ("fn_80003200", "get_pixel_count", "a name nothing defines"),
    ("fn_80003200", None, "yours holds a plain number")])
def test_another_function(project, theirs, yours, said):
    line, = _found(project, [(theirs, REL24, 0)], [yours and (yours, REL24, 0)])
    assert line.startswith("+0x0: the original refers to fn_80003200") and said in line


def test_the_compilers_helpers_and_the_c_library_have_no_verdict(project):
    for name in ("_savegpr_14", "__adddf3", "memset", "sqrtf"):
        assert _found(project, [("fn_80003200", REL24, 0)], [(name, REL24, 0)]) == []


def test_a_constant_of_its_own_is_compared_with_the_games(project):
    number = [("lbl_80004010", HA, 0), ("lbl_80004010", LO, 0)]
    own = [("", HA, 0), ("", LO, 0)]
    assert _found(project, number, own, data=struct.pack(">ff", 600.0, 1.0)) == []  # (what's after it isn't it)
    line, = _found(project, number, own, data=bytes(4))
    assert "00000000, where the original has 44160000 (600.0 as a number)" in line


def test_a_variable_of_its_own_is_right_only_when_no_other_function_uses_the_games(project):
    refs, own = [("lbl_80005000", SDA21, 0)], [("counter", SDA21, 0)]
    assert _found(project, refs, own, variable="counter") == []
    (project / "build/other.o").write_bytes(_object(refs).replace(b"fn_80003100", b"fn_80003300"))
    units = [{"target_path": "build/t.o"}, {"target_path": "build/other.o"}]
    (project / "objdiff.json").write_text(json.dumps({"units": units, "changed": True}))
    elfrefs._project.cache_clear()
    elfrefs._conflicts.cache_clear()
    line, = _found(project, refs, own, variable="counter")
    assert "a variable of its own (static): fn_80003300 uses the game's too" in line


def test_what_isnt_an_elf_object_or_has_no_symbols_has_no_verdict(tmp_path):
    (tmp_path / "a.obj").write_bytes(b"\x4c\x01")
    assert elfrefs.conflicts(tmp_path, tmp_path / "a.obj", tmp_path / "a.obj", "f") == []
    assert elfrefs.conflicts(tmp_path, None, tmp_path / "none.o", "f") == []


def test_the_progress_report_doesnt_count_it(project):
    _found(project, [("fn_80003200", REL24, 0)], [("fn_80003300", REL24, 0)])
    rep = {"units": [{"name": "u", "functions": [{"name": "fn_80003100", "size": "4", "fuzzy_match_percent": 100.0}],
                      "measures": {"matched_functions": 1, "total_functions": 1}}], "measures": {"matched_functions": 1, "total_functions": 1}}
    assert objdiff.subtract_conflicts(project, rep)["measures"]["matched_functions"] == 0


def test_a_kept_prodg_match_is_checked_by_the_object_of_the_same_c(project):
    for folder in ("src/prodg", "build/prodg"):
        (project / folder).mkdir(parents=True)
    (project / "build/t.o").write_bytes(_object([("fn_80003200", REL24, 0)]))
    (project / "build/prodg/fn_80003100.o").write_bytes(_object([("fn_80003300", REL24, 0)]))
    (project / "build/prodg/fn_80003100.c").write_text('#include "common.h"\nint a;')
    kept = project / "src/prodg/fn_80003100.c"
    kept.write_text('#include "common.h"\n\nint a;\n')
    assert len(prodg.wrong(project, project / "build/t.o", "fn_80003100")) == 1
    kept.write_text("int b;")  # (compiled since to something else: no verdict)
    assert prodg.wrong(project, project / "build/t.o", "fn_80003100") == []
