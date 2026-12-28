"""Offline unit tests for PC/Xbox compile, cache, and disassembly speedups:
- tools/compile.py runs tools/names.py in-process instead of spawning a second Python interpreter;
- tools/configure.py writes a compact build/<version>/names_map.json so names.py avoids re-parsing a multi-MB
  functions.json when fresh, while falling back transparently when missing, stale, or unreadable;
- rtti, forks/convention, and pc/scratch retain multiple concurrent projects in thread-safe bounded LRU caches
  instead of clearing on every project switch, and rtti._read() serializes concurrent startup briefs per project;
- forks/convention.instructions() disassembles a function in a single Capstone pass instead of twice.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from capstone import x86

from decompnet.consoles.pc import rtti, scratch
from decompnet.forks import convention

TEMPLATE_TOOLS = Path(scratch.__file__).with_name("project_template") / "tools"
BASE = 0x400000
TEXT = 0x401000
RDATA = 0x402000


def _load_tool(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _coff(symbols: list[bytes]) -> bytes:
    """Minimal COFF object with a symbol table and string table for testing tools/names.py."""
    sym_offset = 20
    table = bytearray()
    strings = bytearray(4)
    for sym in symbols:
        if len(sym) <= 8:
            entry = sym.ljust(8, b"\0")
        else:
            entry = struct.pack("<II", 0, len(strings))
            strings += sym + b"\0"
        table += entry + struct.pack("<IhHBB", 0, 1, 0, 2, 0)
    struct.pack_into("<I", strings, 0, len(strings))
    header = struct.pack("<HHIIIHH", 0x14C, 0, 0, sym_offset, len(symbols), 0, 0)
    return header + bytes(table) + bytes(strings)


def _coff_names(data: bytes) -> list[bytes]:
    sym_at, count = struct.unpack_from("<II", data, 8)
    strings_at = sym_at + 18 * count
    strings = data[strings_at:]
    out = []
    i = 0
    while i < count:
        at = sym_at + 18 * i
        raw = data[at:at + 8]
        if raw[:4] == b"\0\0\0\0":
            off = struct.unpack_from("<I", raw, 4)[0]
            out.append(strings[off:strings.index(b"\0", off)])
        else:
            out.append(raw.rstrip(b"\0"))
        i += 1 + data[at + 17]
    return out


def _minimal_pe(code: bytes = b"\x33\xC0\xC3") -> bytes:
    """Minimal valid 32-bit x86 PE with .text at 0x401000 and .rdata at 0x402000."""
    text = code.ljust(0x200, b"\x90")
    rdata = bytearray(0x200)
    head = bytearray(0x400)
    head[:2], head[0x3C:0x40], head[0x40:0x44] = b"MZ", struct.pack("<I", 0x40), b"PE\0\0"
    struct.pack_into("<HHIIIHH", head, 0x44, scratch.MACHINE_I386, 2, 0, 0, 0, 0xE0, 0x102)
    opt = 0x58
    struct.pack_into("<H", head, opt, scratch.PE32_MAGIC)
    struct.pack_into("<I", head, opt + scratch.ENTRY_AT, TEXT - BASE)
    struct.pack_into("<I", head, opt + scratch.IMAGE_BASE_AT, BASE)
    struct.pack_into("<I", head, opt + scratch.IMAGE_SIZE_AT, 0x3000)
    struct.pack_into("<8sIIIIIIHHI", head, opt + 0xE0, b".text", len(text), TEXT - BASE, len(text), 0x400,
                     0, 0, 0, 0, scratch.CODE_AND_EXECUTABLE)
    struct.pack_into("<8sIIIIIIHHI", head, opt + 0xE0 + scratch.SECTION_HEADER_BYTES, b".rdata", len(rdata),
                     RDATA - BASE, len(rdata), 0x600, 0, 0, 0, 0, 0x40000040)
    return bytes(head) + text + bytes(rdata)


def _make_pc_project(root: Path, code: bytes = b"\x33\xC0\xC3", func_size: int = 3) -> tuple[Path, dict]:
    (root / "orig").mkdir(parents=True, exist_ok=True)
    (root / "orig" / "game.exe").write_bytes(_minimal_pe(code))
    cfg_dir = root / "config" / "game"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    info = {
        "exe": "orig/game.exe",
        "units": {
            "text_00401000": [
                {"name": "_func_00401000", "addr": TEXT, "offset": 0x400, "size": func_size, "relocs": []},
            ],
        },
        "names": {},
    }
    (cfg_dir / "functions.json").write_text(json.dumps(info), encoding="utf-8")
    manifest = {"platform": "pc", "version": "game", "game": {"path": "orig/game.exe"}}
    (root / ".decomp.wtf.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root, manifest


def test_compile_py_renames_symbols_in_process_without_spawning_names_subprocess(tmp_path, monkeypatch):
    """compile.py must rename symbols in-process using sibling tools/names.py so every PC/Xbox compile spawns only
    the compiler subprocess instead of a second Python interpreter."""
    proj = tmp_path / "proj"
    shutil.copytree(TEMPLATE_TOOLS, proj / "tools")
    cfg = proj / "config" / "TEST" / "functions.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({
        "exe": "orig/test.exe",
        "units": {
            "u": [{
                "name": "@func_00401000@8",
                "addr": 0x00401000,
                "size": 16,
                "relocs": [[2, 6, "_D_00405000", 0]],
            }],
        },
        "names": {"func_00401000": "UpdateTown"},
    }), encoding="utf-8")
    (proj / "src" / "auto").mkdir(parents=True)
    (proj / "src" / "auto" / "u.cpp").write_text("void UpdateTown() {}\n", encoding="utf-8")
    obj = proj / "build" / "TEST" / "src" / "auto" / "u.obj"
    raw_obj = _coff([b"?UpdateTown@@YAXXZ", b"?D_00405000@@3HA", b"_other_symbol"])

    compile_py = _load_tool(proj / "tools" / "compile.py", "pc_perf_compile")
    spawned: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        spawned.append(cmd)
        obj.parent.mkdir(parents=True, exist_ok=True)
        obj.write_bytes(raw_obj)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(compile_py.subprocess, "run", fake_run)
    monkeypatch.chdir(proj)
    monkeypatch.syspath_prepend(str(proj / "tools"))
    monkeypatch.delitem(sys.modules, "names", raising=False)
    monkeypatch.setattr(sys, "argv", [
        "compile.py", "--compiler", "cl.exe", "--config", "config/TEST/functions.json",
        "--source", "src/auto/u.cpp", "--output", str(obj), "--", "/c",
    ])
    try:
        assert compile_py.main() == 0
        assert Path(sys.modules["names"].__file__).resolve() == (proj / "tools" / "names.py").resolve()
    finally:
        sys.modules.pop("names", None)
    assert len(spawned) == 1 and spawned[0][0] == "cl.exe"
    assert _coff_names(obj.read_bytes()) == [b"@func_00401000@8", b"_D_00405000", b"_other_symbol"]


def test_configure_writes_compact_names_map_and_names_py_uses_it_or_falls_back(tmp_path, monkeypatch):
    """configure.py writes build/<version>/names_map.json without functions.json's relocation arrays; names.py reads
    it without opening functions.json when fresh, produces identical bytes, and falls back when missing/stale/corrupt."""
    proj = tmp_path / "proj"
    shutil.copytree(TEMPLATE_TOOLS, proj / "tools")
    (proj / "src" / "auto").mkdir(parents=True)
    (proj / "src" / "auto" / "u.cpp").write_text("int f() { return 0; }\n", encoding="utf-8")
    (proj / "include").mkdir()
    msvc_root = tmp_path / "msvc"
    (msvc_root / "6.0" / "Bin").mkdir(parents=True)
    (msvc_root / "6.0" / "Include").mkdir(parents=True)
    (msvc_root / "6.0" / "Bin" / "CL.EXE").write_bytes(b"")

    cfg = proj / "config" / "TEST" / "functions.json"
    cfg.parent.mkdir(parents=True)
    info = {
        "exe": "orig/test.exe",
        "units": {
            "u": [
                {
                    "name": "@func_00401000@8",
                    "addr": 0x00401000,
                    "size": 32,
                    "relocs": [
                        [2, 6, "_D_00405000", 0],
                        [8, 20, "_func_00401020", 0],
                        [14, 6, "__imp__Sleep@4", 0],
                    ],
                },
                {
                    "name": "_func_00401020",
                    "addr": 0x00401020,
                    "size": 16,
                    "relocs": [],
                },
            ],
        },
        "names": {"func_00401000": "Town::Update", "func_00401020": "CFoo::CFoo"},
    }
    cfg.write_text(json.dumps(info, indent=2), encoding="utf-8")

    subprocess.run([sys.executable, str(proj / "tools" / "configure.py"), "TEST", "--msvc", str(msvc_root)],
                   cwd=proj, check=True, capture_output=True, timeout=30)

    ninja = (proj / "build.ninja").read_text(encoding="utf-8")
    assert "tools/names.py" in ninja.split("build build.ninja: configure", 1)[1].split("\ndefault ", 1)[0]

    map_path = proj / "build" / "TEST" / "names_map.json"
    assert map_path.is_file()
    compact = json.loads(map_path.read_text(encoding="utf-8"))
    assert "relocs" not in json.dumps(compact) and "units" not in compact
    assert compact["wanted"] == {
        "func_00401000": "@func_00401000@8",
        "D_00405000": "_D_00405000",
        "func_00401020": "_func_00401020",
    }
    assert compact["names"] == info["names"]

    names_mod = _load_tool(proj / "tools" / "names.py", "pc_perf_names")
    raw_obj = _coff([b"?Update@Town@@QAEXXZ", b"??0CFoo@@QAE@XZ", b"?D_00405000@@3HA", b"_keep_me"])
    expected = names_mod.rename(raw_obj, names_mod.wanted(info), names_mod.real_names(info), names_mod.x64(info))

    # Fresh compact map: must not read functions.json at all and must match reference bytes identically.
    read_paths: list[Path] = []
    real_read_text = Path.read_text

    def spy_read_text(self, *args, **kwargs):
        read_paths.append(self.resolve())
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy_read_text)
    obj = proj / "build" / "TEST" / "src" / "auto" / "u.obj"
    obj.parent.mkdir(parents=True, exist_ok=True)
    obj.write_bytes(raw_obj)
    names_mod.rename_object(cfg, obj)
    assert obj.read_bytes() == expected
    assert map_path.resolve() in read_paths and cfg.resolve() not in read_paths

    # Stale map (functions.json updated with a new real name): transparently falls back to functions.json.
    read_paths.clear()
    updated = {**info, "names": {**info["names"], "func_00401000": "Town::Tick"}}
    cfg.write_text(json.dumps(updated, indent=2), encoding="utf-8")
    obj_tick = _coff([b"?Tick@Town@@QAEXXZ", b"??0CFoo@@QAE@XZ", b"?D_00405000@@3HA", b"_keep_me"])
    obj.write_bytes(obj_tick)
    names_mod.rename_object(cfg, obj)
    assert cfg.resolve() in read_paths
    assert _coff_names(obj.read_bytes()) == [b"@func_00401000@8", b"_func_00401020", b"_D_00405000", b"_keep_me"]

    # Unstamped map (missing config_mtime_ns / config_size): rejected strictly, falls back to functions.json.
    read_paths.clear()
    map_path.write_text(json.dumps({"wanted": compact["wanted"], "names": compact["names"]}), encoding="utf-8")
    obj.write_bytes(obj_tick)
    names_mod.rename_object(cfg, obj)
    assert cfg.resolve() in read_paths
    assert _coff_names(obj.read_bytes()) == [b"@func_00401000@8", b"_func_00401020", b"_D_00405000", b"_keep_me"]

    # Corrupt map with newer mtime: falls back cleanly to functions.json.
    map_path.write_text("{corrupt", encoding="utf-8")
    future = time.time() + 10
    os.utime(map_path, (future, future))
    obj.write_bytes(obj_tick)
    names_mod.rename_object(cfg, obj)
    assert _coff_names(obj.read_bytes()) == [b"@func_00401000@8", b"_func_00401020", b"_D_00405000", b"_keep_me"]

    # Missing map (older generated project) + CLI backwards compatibility.
    map_path.unlink()
    obj.write_bytes(obj_tick)
    monkeypatch.undo()
    subprocess.run([sys.executable, str(proj / "tools" / "names.py"), str(cfg), str(obj)],
                   cwd=proj, check=True, capture_output=True, timeout=30)
    assert _coff_names(obj.read_bytes()) == [b"@func_00401000@8", b"_func_00401020", b"_D_00405000", b"_keep_me"]

    # 64-bit program: machine == "x64" is preserved in names_map.json so C names keep no leading underscore.
    x64_info = {
        "exe": "orig/test64.exe",
        "machine": "x64",
        "units": {
            "u": [{
                "name": "func_140001000",
                "addr": 0x140001000,
                "size": 16,
                "relocs": [[3, 4, "D_140003000", 0]],
            }],
        },
        "names": {"func_140001000": "UpdateWorld"},
    }
    cfg.write_text(json.dumps(x64_info), encoding="utf-8")
    subprocess.run([sys.executable, str(proj / "tools" / "configure.py"), "TEST", "--msvc", str(msvc_root)],
                   cwd=proj, check=True, capture_output=True, timeout=30)
    compact_x64 = json.loads(map_path.read_text(encoding="utf-8"))
    assert compact_x64["machine"] == "x64"
    x64_obj = _coff([b"UpdateWorld", b"D_140003000", b"D_140004000"])
    obj.write_bytes(x64_obj)
    names_mod.rename_object(cfg, obj)
    assert _coff_names(obj.read_bytes()) == [b"func_140001000", b"D_140003000", b"D_140004000"]


def test_rtti_lru_retains_multiple_projects_and_evicts_oldest(tmp_path, monkeypatch):
    """Touching project A, then B, then A must NOT recompute A; exceeding _CACHE_MAX evicts the least-recently-used."""
    monkeypatch.setattr(rtti, "_FOUND", rtti.OrderedDict())
    monkeypatch.setattr(rtti, "_FACTS", rtti.OrderedDict())
    recover_calls: list[Path] = []
    real_recover = rtti.recover

    def counting_recover(pe, *args, **kwargs):
        recover_calls.append(pe)
        return real_recover(pe, *args, **kwargs)

    monkeypatch.setattr(rtti, "recover", counting_recover)

    proj_a, man_a = _make_pc_project(tmp_path / "proj_a")
    proj_b, man_b = _make_pc_project(tmp_path / "proj_b")

    res_a1 = rtti.for_project(proj_a, man_a)
    res_b1 = rtti.for_project(proj_b, man_b)
    res_a2 = rtti.for_project(proj_a, man_a)
    assert res_a1 is res_a2 and res_b1 is not None
    assert len(recover_calls) == 2  # A once, B once; second A was a cache hit

    # Fill past _CACHE_MAX with fresh projects: B (least recently used, since A was touched after B) must be evicted.
    for i in range(rtti._CACHE_MAX - 1):
        p, m = _make_pc_project(tmp_path / f"extra_{i}")
        assert rtti.for_project(p, m) is not None
    assert len(rtti._FOUND) == rtti._CACHE_MAX
    assert len(rtti._FACTS) == rtti._CACHE_MAX
    before = len(recover_calls)
    assert rtti.for_project(proj_a, man_a) is res_a1  # A is still retained
    assert len(recover_calls) == before
    assert rtti.for_project(proj_b, man_b) is not None  # B was evicted and recomputed
    assert len(recover_calls) == before + 1


def test_rtti_concurrent_startup_briefs_do_not_stampede(tmp_path, monkeypatch):
    """Concurrent threads requesting the same uncached project must serialize per project and compute RTTI once."""
    monkeypatch.setattr(rtti, "_FOUND", rtti.OrderedDict())
    monkeypatch.setattr(rtti, "_FACTS", rtti.OrderedDict())
    monkeypatch.setattr(rtti, "_PROJECT_LOCKS", {})
    proj, manifest = _make_pc_project(tmp_path / "stampede")
    calls = 0
    real_recover = rtti.recover

    def slow_recover(*args, **kwargs):
        nonlocal calls
        calls += 1
        time.sleep(0.05)
        return real_recover(*args, **kwargs)

    monkeypatch.setattr(rtti, "recover", slow_recover)

    workers = 6
    barrier = threading.Barrier(workers)
    results: list[object] = [None] * workers
    errors: list[BaseException] = []

    def run(idx: int) -> None:
        try:
            barrier.wait(timeout=5)
            results[idx] = rtti.for_project(proj, manifest)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    assert calls == 1
    assert results[0] is not None and all(r is results[0] for r in results)
    assert rtti._PROJECT_LOCKS == {}


def test_convention_load_lru_retains_multiple_projects_and_evicts_oldest(tmp_path, monkeypatch):
    """convention.load() must keep concurrent projects in its bounded LRU cache instead of clearing on each switch."""
    monkeypatch.setattr(convention, "_CACHE", convention.OrderedDict())
    indexed: list[int] = []
    real_index = convention.index

    def counting_index(pe, info):
        indexed.append(1)
        return real_index(pe, info)

    monkeypatch.setattr(convention, "index", counting_index)

    proj_a, man_a = _make_pc_project(tmp_path / "conv_a")
    proj_b, man_b = _make_pc_project(tmp_path / "conv_b")

    pa1 = convention.load(proj_a, man_a)
    pb1 = convention.load(proj_b, man_b)
    pa2 = convention.load(proj_a, man_a)
    assert pa1 is pa2 and pb1 is not None
    assert len(indexed) == 2

    for i in range(convention._CACHE_MAX - 1):
        p, m = _make_pc_project(tmp_path / f"conv_extra_{i}")
        convention.load(p, m)
    assert len(convention._CACHE) == convention._CACHE_MAX
    before = len(indexed)
    assert convention.load(proj_a, man_a) is pa1
    assert len(indexed) == before
    convention.load(proj_b, man_b)  # B was least recently used -> recomputed
    assert len(indexed) == before + 1


def test_scratch_programs_and_ranges_lru_retain_multiple_projects(tmp_path, monkeypatch):
    """scratch._PROGRAMS and scratch._RANGES must keep concurrent projects cached instead of thrashing."""
    monkeypatch.setattr(scratch, "_PROGRAMS", scratch.OrderedDict())
    monkeypatch.setattr(scratch, "_RANGES", scratch.OrderedDict())
    pe_reads: list[int] = []
    real_read_pe = scratch.read_pe

    def counting_read_pe(data):
        pe_reads.append(1)
        return real_read_pe(data)

    monkeypatch.setattr(scratch, "read_pe", counting_read_pe)

    proj_a, man_a = _make_pc_project(tmp_path / "scr_a", b"\xB8\x11\x22\x33\x44\xC3", 6)
    proj_b, man_b = _make_pc_project(tmp_path / "scr_b", b"\xB8\x55\x66\x77\x88\xC3", 6)

    assert scratch.data_bytes(proj_a, man_a, TEXT, 6) == b"\xB8\x11\x22\x33\x44\xC3"
    assert scratch.data_bytes(proj_b, man_b, TEXT, 6) == b"\xB8\x55\x66\x77\x88\xC3"
    assert scratch.data_bytes(proj_a, man_a, TEXT, 6) == b"\xB8\x11\x22\x33\x44\xC3"
    assert len(pe_reads) == 2  # A once, B once; second A hit _PROGRAMS

    for i in range(scratch._PROGRAMS_MAX - 1):
        p, m = _make_pc_project(tmp_path / f"scr_extra_{i}")
        assert scratch.data_bytes(p, m, TEXT, 3) == b"\x33\xC0\xC3"
    assert len(scratch._PROGRAMS) == scratch._PROGRAMS_MAX
    before = len(pe_reads)
    assert scratch.data_bytes(proj_a, man_a, TEXT, 6) == b"\xB8\x11\x22\x33\x44\xC3"
    assert len(pe_reads) == before
    assert scratch.data_bytes(proj_b, man_b, TEXT, 6) == b"\xB8\x55\x66\x77\x88\xC3"
    assert len(pe_reads) == before + 1

    # _RANGES LRU retention (backdate timestamps past _stamps()'s 2s recency window so entries are cached).
    old = time.time() - 10
    for p in (proj_a, proj_b):
        for f in (p / "orig" / "game.exe", p / "config" / "game" / "functions.json"):
            os.utime(f, (old, old))
    spans_calls: list[int] = []
    real_spans = scratch.unit_spans

    def counting_spans(*args, **kwargs):
        spans_calls.append(1)
        return real_spans(*args, **kwargs)

    monkeypatch.setattr(scratch, "unit_spans", counting_spans)
    ra1 = scratch.file_ranges(proj_a, "game")
    rb1 = scratch.file_ranges(proj_b, "game")
    ra2 = scratch.file_ranges(proj_a, "game")
    assert ra1 == ra2 and rb1
    assert len(spans_calls) == 2


def _reference_two_pass(code: bytes, addr: int) -> tuple[list[tuple[int, int, str, str]], int]:
    """Original two-pass code_end + disasm implementation for exact equivalence testing."""
    end = addr + len(code)
    for ins in convention._md.disasm(code, addr):
        for op in ins.operands:
            if op.type == x86.X86_OP_MEM and ins.disp_size == 4:
                disp = op.mem.disp & 0xFFFFFFFF
                if ins.address < disp < end and ((op.mem.scale == 4 and ins.id == x86.X86_INS_JMP) or op.size == 1):
                    end = disp
    insns = [(i.address, i.size, i.mnemonic, i.op_str) for i in convention._md.disasm(code[:end - addr], addr)]
    return insns, end


def test_convention_instructions_single_pass_matches_two_pass_and_disassembles_once(monkeypatch):
    """instructions() must disassemble a function once instead of twice while returning identical instructions."""
    addr = 0x00401000
    # 1. Plain function with no tables: push esi; mov eax, [esp+8]; pop esi; ret
    plain = b"\x56\x8B\x44\x24\x08\x5E\xC3"
    # 2. Function with 4-byte jump table: jmp dword ptr [eax*4 + 0x401009]; ret; ret; <2 dword entries>
    jt_addr = addr + 9
    with_jump_table = b"\xFF\x24\x85" + struct.pack("<I", jt_addr) + b"\xC3\xC3" + struct.pack("<II", addr + 7, addr + 8)
    # 3. Function with byte index table: movzx eax, byte ptr [eax + 0x401008]; ret; <4 table bytes>
    bt_addr = addr + 8
    with_byte_table = b"\x0F\xB6\x80" + struct.pack("<I", bt_addr) + b"\xC3" + b"\x00\x01\x02\x03"
    # 4. Degenerate straddling case: table address points into the middle of the following 5-byte mov eax, imm32
    straddle_addr = addr + 9
    straddling = b"\xFF\x24\x85" + struct.pack("<I", straddle_addr) + b"\xB8\x11\x22\x33\x44\xC3"

    real_md = convention._md
    disasm_calls = 0

    class CountingMd:
        def disasm(self, code, start):
            nonlocal disasm_calls
            disasm_calls += 1
            return real_md.disasm(code, start)

    expected = {name: _reference_two_pass(blob, addr) for name, blob in (
        ("plain", plain),
        ("jump_table", with_jump_table),
        ("byte_table", with_byte_table),
        ("straddling", straddling),
    )}

    monkeypatch.setattr(convention, "_md", CountingMd())
    for name, blob in (("plain", plain), ("jump_table", with_jump_table), ("byte_table", with_byte_table)):
        disasm_calls = 0
        got = [(i.address, i.size, i.mnemonic, i.op_str) for i in convention.instructions(blob, addr)]
        assert disasm_calls == 1, f"{name} called disasm {disasm_calls} times"
        assert got == expected[name][0], name
        assert convention.code_end(blob, addr) == expected[name][1], name

    # Degenerate straddling case still matches two-pass output identically.
    got_straddle = [(i.address, i.size, i.mnemonic, i.op_str) for i in convention.instructions(straddling, addr)]
    assert got_straddle == expected["straddling"][0]
    assert convention.code_end(straddling, addr) == expected["straddling"][1]
