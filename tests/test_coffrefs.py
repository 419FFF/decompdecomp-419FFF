"""An instruction that stores an address in a global holds two, and objdiff tells of the first only (forks/coffrefs.py)."""

import json
import struct

from decompnet.forks import coffrefs, objdiff

STORE = b"\xc7\x05" + bytes(8)  # mov dword ptr [global], <a number or an address>
RET = b"\xc3"


def _object(code: bytes, relocs: list[tuple[int, bytes]], machine: int = 0x14C, name: bytes = b"_func_1") -> bytes:
    """A COFF object of one function and its DIR32 relocations."""
    names = [name, *dict.fromkeys(n for _, n in relocs if n != name)]
    strings, table = bytearray(4), b""
    for i, n in enumerate(names):
        table += struct.pack("<II", 0, len(strings)) + struct.pack("<IhHBB", 0, 0 if i else 1, 0x20, 2, 0)
        strings += n + b"\0"
    struct.pack_into("<I", strings, 0, len(strings))
    rel = b"".join(struct.pack("<IIH", off, names.index(n), 6) for off, n in relocs)
    head = struct.pack("<8sIIIIIIHHI", b".text", 0, 0, len(code), 60, 60 + len(code), 0, len(relocs), 0, 0x60000020)
    return struct.pack("<HHIIIHH", machine, 1, 0, 60 + len(code) + len(rel), len(names), 0, 0) + head + code + rel \
        + table + bytes(strings)


def _pair(tmp_path, theirs, yours):
    a, b = tmp_path / "target.obj", tmp_path / "base.obj"
    a.write_bytes(theirs), b.write_bytes(yours)
    return a, b


def _diff(monkeypatch, tmp_path, a, b, texts):
    def side(text):
        return {"symbols": [{"name": "_func_1", "kind": "SYMBOL_FUNCTION", "size": "11", "match_percent": 100.0,
                             "instructions": [{"instruction": {"formatted": text, "size": 10}},
                                              {"instruction": {"formatted": "ret", "size": 1}}]}]}
    monkeypatch.setattr(objdiff, "_run", lambda *args, **kwargs: json.dumps({"left": side(texts[0]), "right": side(texts[1])}))
    return objdiff.diff(a, b, "_func_1", cwd=tmp_path)


HOOK = "mov dword ptr [_D_hook], 0x0"
CALLBACK = _object(STORE + RET, [(2, b"_D_hook"), (6, b"_func_2")])
CLEARED = _object(STORE + RET, [(2, b"_D_hook")])


def test_a_plain_zero_for_a_callbacks_address_is_no_match_and_the_diff_names_the_callback(monkeypatch, tmp_path):
    d = _diff(monkeypatch, tmp_path, *_pair(tmp_path, CALLBACK, CLEARED), (HOOK, HOOK))
    assert d.rows[0] == ("i", "mov dword ptr [_D_hook], _func_2", HOOK)
    assert not d.matched and d.unit_scores["_func_1"] < 100
    assert "address of _func_2" in d.literals_note() and "_func_2" in d.refs


def test_the_callbacks_address_matches(monkeypatch, tmp_path):
    d = _diff(monkeypatch, tmp_path, *_pair(tmp_path, CALLBACK, CALLBACK), (HOOK, HOOK))
    assert d.matched and d.unit_scores["_func_1"] == 100.0 and not d.renamed
    assert d.rows[0][0] == " "


def test_another_callback_is_told_as_a_reference_under_another_name(monkeypatch, tmp_path):
    other = _object(STORE + RET, [(2, b"_D_hook"), (6, b"_func_3")])
    d = _diff(monkeypatch, tmp_path, *_pair(tmp_path, CALLBACK, other), (HOOK, HOOK))
    assert d.renamed == [("_func_2", "_func_3")]


def test_a_real_zero_still_matches(monkeypatch, tmp_path):
    d = _diff(monkeypatch, tmp_path, *_pair(tmp_path, CLEARED, CLEARED), (HOOK, HOOK))
    assert d.matched and d.rows[0] == (" ", HOOK, HOOK)


def test_a_functions_own_address_and_an_offset_are_named(tmp_path):
    code = STORE[:6] + struct.pack("<I", 0) + STORE[:6] + struct.pack("<I", 0x10) + RET
    a, _ = _pair(tmp_path, _object(code, [(2, b"_D_hook"), (6, b"_func_1"), (12, b"_D_hook"), (16, b"_D_table")]), b"")
    fn = coffrefs.functions(a)["_func_1"]
    assert fn.within(0, 10) == ["_D_hook", "_func_1"] and fn.within(10, 10) == ["_D_hook", "_D_table+0x10"]


def test_other_objects_have_no_verdict(tmp_path):
    a, b = _pair(tmp_path, _object(STORE + RET, [(2, b"_D_hook")], machine=0x8664), b"\x7fELF")
    assert coffrefs.functions(a) == coffrefs.functions(b) == coffrefs.functions(None) == {}


def test_the_progress_report_doesnt_count_it(tmp_path):
    _pair(tmp_path, CALLBACK, CLEARED)
    (tmp_path / "objdiff.json").write_text(json.dumps(
        {"units": [{"name": "u", "target_path": "target.obj", "base_path": "base.obj"}]}))
    measures = {"matched_functions": 1, "total_functions": 1, "matched_code": "11", "total_code": "11"}
    rep = {"measures": dict(measures), "units": [{"name": "u", "measures": dict(measures), "functions": [
        {"name": "_func_1", "size": "11", "fuzzy_match_percent": 100.0}]}]}
    out = objdiff.subtract_conflicts(tmp_path, rep)
    assert out["measures"]["matched_functions"] == 0 and out["units"][0]["functions"][0]["fuzzy_match_percent"] < 100
