"""Regression tests for Windows-safe atomic writes, batched whole-game/range compiler switching,
and linear-time x64 gap sweeping."""

from __future__ import annotations

import json
import os
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from decompnet import consoles
from decompnet.app.engine import RomNetwork
from decompnet.consoles import Compiler
from decompnet.consoles.gc_wii import scratch as gc_scratch
from decompnet.consoles.nds import scratch as nds_scratch
from decompnet.consoles.pc import scratch as pc_scratch
from decompnet.forks import project as fork_project
from decompnet.forks.project import ForkProject, Unit, replace_file, write_whole


def test_replace_file_retries_transient_windows_locks_and_propagates_other_errors(tmp_path, monkeypatch):
    """Windows raises PermissionError (WinError 5) or sharing violation (WinError 32) when another reader or
    scanner briefly holds the target file open; replace_file retries those and raises other OSErrors at once."""
    dst = tmp_path / "file_compilers.json"
    dst.write_text("{}\n", encoding="utf-8")
    real_replace = os.replace
    sleeps: list[float] = []
    attempts = {"n": 0}

    def flaky_replace(src, target):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise PermissionError(13, "Access is denied")
        if attempts["n"] == 3:
            err = OSError(13, "Sharing violation")
            err.winerror = 32
            raise err
        return real_replace(src, target)

    monkeypatch.setattr(fork_project.os, "replace", flaky_replace)
    monkeypatch.setattr(fork_project.time, "sleep", sleeps.append)

    write_whole(dst, '{"src/a.cpp": "11.0"}\n')
    assert json.loads(dst.read_text(encoding="utf-8")) == {"src/a.cpp": "11.0"}
    assert attempts["n"] == 4 and len(sleeps) == 3
    assert list(tmp_path.glob("*.tmp")) == []

    # Non-transient OSErrors (neither PermissionError nor WinError 32) fail immediately without sleeping.
    sleeps.clear()
    src = tmp_path / "missing.tmp"
    monkeypatch.setattr(fork_project.os, "replace", lambda s, d: (_ for _ in ()).throw(FileNotFoundError("gone")))
    with pytest.raises(FileNotFoundError):
        replace_file(src, dst)
    assert sleeps == []


def test_pc_and_nds_file_compilers_use_write_whole_and_batch_writes(tmp_path, monkeypatch):
    """PC, NDS and GC/Wii each update multiple source files' compilers in one atomic write_whole call."""
    writes: list[Path] = []
    real_write = fork_project.write_whole

    def spy_write(path: Path, text: str, **kw) -> None:
        writes.append(path)
        real_write(path, text, **kw)

    monkeypatch.setattr(pc_scratch, "write_whole", spy_write)
    monkeypatch.setattr(nds_scratch, "write_whole", spy_write)
    monkeypatch.setattr(gc_scratch, "write_whole", spy_write)

    # PC
    pc_root = tmp_path / "pc"
    (pc_root / "config" / "game").mkdir(parents=True)
    (pc_root / "config" / "game" / "file_compilers.json").write_text("{}\n", encoding="utf-8")
    (pc_root / ".decomp.wtf.json").write_text(json.dumps({"version": "game", "compiler": "MSVC/14.16-x64"}))
    pc_fp = ForkProject(pc_root)
    writes.clear()
    changed = consoles.get("pc").set_file_compilers(
        pc_fp,
        {"src/auto/a.cpp": "MSVC/own-17.0.50522-x64", "src/auto/b.cpp": "MSVC/own-17.0.50522-x64"},
    )
    assert changed == ["config/game/file_compilers.json"] and len(writes) == 1
    assert pc_scratch.file_compilers(pc_root, "game") == {
        "src/auto/a.cpp": "own-17.0.50522-x64",
        "src/auto/b.cpp": "own-17.0.50522-x64",
    }

    # NDS
    nds_root = tmp_path / "nds"
    (nds_root / "config" / "adqe" / "arm9").mkdir(parents=True)
    (nds_root / "config" / "adqe" / "arm9" / "file_compilers.json").write_text("{}\n", encoding="utf-8")
    (nds_root / ".decomp.wtf.json").write_text(json.dumps({"version": "adqe", "compiler": "DS/2.0/sp1p5"}))
    nds_fp = ForkProject(nds_root)
    writes.clear()
    changed = consoles.get("nds").set_file_compilers(
        nds_fp,
        {"src/auto/a.c": "DS/1.2/sp4", "src/auto/b.c": "DS/1.2/sp4"},
    )
    assert changed == ["config/adqe/arm9/file_compilers.json"] and len(writes) == 1
    assert nds_scratch.file_compilers(nds_root, "adqe") == {
        "src/auto/a.c": "1.2/sp4",
        "src/auto/b.c": "1.2/sp4",
    }

    # GameCube / Wii
    gc_root = tmp_path / "gc"
    gc_root.mkdir()
    (gc_root / ".decomp.wtf.json").write_text(
        json.dumps({"created": "from scratch", "version": "GALE01", "compiler": "GC/1.3.2"})
    )
    (gc_root / "configure.py").write_text(
        'config.linker_version = "GC/1.3.2"\n'
        'config.src_dir = "src"\n'
        'config.libs = [\n'
        '    {\n'
        '        "lib": "game",\n'
        '        "mw_version": config.linker_version,\n'
        '        "objects": [\n'
        '            Object(NonMatching, "auto/a.c"),\n'
        '            Object(NonMatching, "auto/b.c"),\n'
        '        ],\n'
        '    },\n'
        ']\n',
        encoding="utf-8",
    )
    gc_fp = ForkProject(gc_root)
    writes.clear()
    changed = consoles.get("gc").set_file_compilers(
        gc_fp,
        {"src/auto/a.c": "GC/1.2.5", "src/auto/b.c": "GC/1.2.5"},
    )
    assert changed == ["configure.py"] and len(writes) == 1
    assert gc_scratch.object_compiler(gc_root, "src", "src/auto/a.c") == "GC/1.2.5"
    assert gc_scratch.object_compiler(gc_root, "src", "src/auto/b.c") == "GC/1.2.5"


def test_set_compiler_everywhere_batches_writes_builds_and_commits_and_reverts_only_broken(tmp_path, monkeypatch):
    """Whole-game compiler switch writes the map once, builds in one batch, reverts only files that fail to
    compile or regress a matched function, and makes a single commit instead of one per source file."""
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "build").mkdir()
    sources = ["src/matched_ok.cpp", "src/matched_regresses.cpp", "src/unmatched_ok.cpp", "src/unmatched_fails.cpp"]
    units = []
    for s in sources:
        (root / s).write_text("// stub\n", encoding="utf-8")
        name = Path(s).stem
        base = root / "build" / f"{name}.obj"
        base.write_bytes(b"obj")
        units.append(Unit(name=name, source=s, target=base, base=base, complete=False, scratch=None))

    net = RomNetwork(tmp_path / "app.db", tmp_path)
    with net.store.tx() as db:
        db.execute("INSERT INTO projects(slug,name,description,arch,big_endian,root,config) VALUES(?,?,?,?,?,?,?)",
                   ("bigpc", "BigPC", "", "x86", 0, str(root),
                    json.dumps({"kind": "fork", "platform": "pc", "ready": True, "compiler": "MSVC/14.16-x64"})))
        pid = db.execute("SELECT id FROM projects WHERE slug='bigpc'").fetchone()["id"]
        db.execute("INSERT INTO functions(project_id,name,vram,size,unit,status) VALUES(?,?,?,?,?,?)",
                   (pid, "fn_ok", 0x1000, 16, "matched_ok", "matched"))
        db.execute("INSERT INTO functions(project_id,name,vram,size,unit,status) VALUES(?,?,?,?,?,?)",
                   (pid, "fn_bad", 0x2000, 16, "matched_regresses", "matched"))

    OLD, NEW = "MSVC/14.16-x64", "MSVC/own-17.0.50522-x64"
    file_map = {s: OLD for s in sources}
    batch_writes: list[dict[str, str]] = []
    build_calls: list[list[str]] = []
    commits: list[tuple[list[str], str]] = []
    owned: list[tuple[str, list[str]]] = []

    class FakeFP:
        def __init__(self):
            self.root = root
            self.home = None
            self.manifest = {"version": "game", "compiler": OLD}

        def units(self):
            return list(units)

        def units_for(self, source: str):
            return [u for u in units if u.source == source]

        def build_units(self, batch):
            build_calls.append([u.name for u in batch])
            out = []
            for u in batch:
                if u.name == "unmatched_fails" and file_map[u.source] == NEW:
                    out.append((False, "error C2065: undeclared"))
                else:
                    out.append((True, ""))
            return out

        def diff(self, unit, _sym):
            comp = file_map[unit.source]
            if unit.name == "matched_ok":
                scores = {"fn_ok": 100.0}
            elif unit.name == "matched_regresses":
                scores = {"fn_bad": 100.0 if comp == OLD else 80.0}
            else:
                scores = {f"fn_{unit.name}": 0.0}
            return SimpleNamespace(unit_scores=scores)

    fake_fp = FakeFP()
    pc_cls = type(consoles.get("pc"))
    monkeypatch.setattr(net.forks, "get",
                        lambda slug: (row := net.project_row(slug), fake_fp, json.loads(row["config"])))
    monkeypatch.setattr(pc_cls, "project_compilers", lambda self, fp: [Compiler(OLD, "2017"), Compiler(NEW, "2012")])
    monkeypatch.setattr(pc_cls, "file_compiler", lambda self, fp, s: OLD if not s else file_map[s])
    monkeypatch.setattr(pc_cls, "set_file_compilers",
                        lambda self, fp, changes: (batch_writes.append(dict(changes)), file_map.update(changes)) and ["config/game/file_compilers.json"])
    monkeypatch.setattr(pc_cls, "set_own_compiler",
                        lambda self, fp, c, srcs: owned.append((c, list(srcs))) or ["config/game/file_compilers.json", "tools/configure.py", ".decomp.wtf.json"])
    monkeypatch.setattr(net.forks, "_commit_paths", lambda proj, fp, paths, msg: commits.append((list(paths), msg)))

    res = net.forks.set_compiler_everywhere("bigpc", NEW, log=lambda *_: None)
    assert res["switched"] == 2 and len(res["stayed"]) == 2
    assert any("fn_bad" in s for s in res["stayed"])
    assert any("unmatched_fails.cpp" in s for s in res["stayed"])
    # Two batch writes (apply all, revert stayed), one commit, and final compiler map preserves only stayed files.
    assert len(batch_writes) == 2 and set(batch_writes[0]) == set(sources)
    assert set(batch_writes[1]) == {"src/matched_regresses.cpp", "src/unmatched_fails.cpp"}
    assert file_map == {
        "src/matched_ok.cpp": NEW,
        "src/unmatched_ok.cpp": NEW,
        "src/matched_regresses.cpp": OLD,
        "src/unmatched_fails.cpp": OLD,
    }
    assert len(commits) == 1 and owned == [(NEW, sorted(sources))]
    # Batched build of all 4 switched units happened in a single build_units call (not 4 separate ones).
    assert any(set(call) == {u.name for u in units} for call in build_calls)


def test_analyse_x64_sweep_scales_linearly_across_many_pdata_gaps():
    """On a 64-bit PE with many .pdata entries, _analyse_x64 shares `starts` across _sweep calls rather than
    rebuilding `set(ordered) - set(data)` per gap and copying `starts` per leaf function."""
    from tests.test_pc import X64_BASE, _tiny_exe64

    n_pdata = 1200
    stride = 0x20  # 8 bytes .pdata function + 8 bytes 0xCC + 3 bytes leaf function + 13 bytes 0xCC
    code = bytearray(n_pdata * stride)
    pdata_entries = bytearray()
    for i in range(n_pdata):
        off = i * stride
        # .pdata function: `sub rsp, 0x28; add rsp, 0x28; ret` (9 bytes)
        code[off:off + 9] = bytes.fromhex("4883ec284883c428c3")
        code[off + 9:off + 16] = b"\xcc" * 7
        # leaf function between .pdata entries: `xor eax, eax; ret` (3 bytes)
        code[off + 16:off + 19] = bytes.fromhex("31c0c3")
        code[off + 19:off + 32] = b"\xcc" * 13
        pdata_entries += struct.pack("<III", 0x1000 + off, 0x1000 + off + 9, 0x2000)

    # Minimal .rdata with a valid 4-byte UNWIND_INFO at +0 and .pdata table right after
    unwind_info = bytes([0x01, 0x04, 0x00, 0x00])  # version 1, no flags, prolog 4, 0 codes
    rdata = unwind_info + bytes(pdata_entries)
    text_rva = 0x1000
    rdata_rva = text_rva + ((len(code) + 0xFFF) & ~0xFFF)
    # Build PE32+ directly with room for big .text and .rdata
    pe_bytes = bytearray(_tiny_exe64(bytes(code), rdata, directories={3: (rdata_rva + 4, len(pdata_entries))}))
    opt = 0x40 + 24
    # Fix .rdata VirtualAddress, SizeOfImage, and UNWIND_INFO RVA inside .pdata entries
    struct.pack_into("<I", pe_bytes, opt + 56, rdata_rva + ((len(rdata) + 0xFFF) & ~0xFFF))
    struct.pack_into("<I", pe_bytes, opt + 0xF0 + 40 + 12, rdata_rva)
    # Patch unwind RVAs in .pdata inside the built image
    pdata_file_off = struct.unpack_from("<I", pe_bytes, opt + 0xF0 + 40 + 20)[0] + 4
    for i in range(n_pdata):
        struct.pack_into("<I", pe_bytes, pdata_file_off + i * 12 + 8, rdata_rva)

    pe = pc_scratch.read_pe(bytes(pe_bytes))
    t0 = time.monotonic()
    funcs = pc_scratch.analyse(pe, [])
    elapsed = time.monotonic() - t0
    addrs = {f.addr - X64_BASE for f in funcs}
    assert len(funcs) == n_pdata * 2
    assert 0x1000 in addrs and 0x1010 in addrs
    assert elapsed < 5.0, f"_analyse_x64 took {elapsed:.2f}s for {n_pdata * 2} functions"


def test_table_end_x64_stops_at_known_starts():
    """When _sweep passes `known=starts` separately from a leaf function's newly discovered `called` set,
    _table_end_x64 still stops at any address in `known`."""
    from tests.test_pc import X64_BASE, _tiny_exe64

    # Two 4-byte RVA entries at 0x1010 pointing into .text (0x1000), followed by a known function start at 0x1014.
    code = bytearray(0x40)
    struct.pack_into("<II", code, 0x10, 0x1000, 0x1000)
    pe = pc_scratch.read_pe(_tiny_exe64(bytes(code)))
    at = X64_BASE + 0x1010
    assert pc_scratch._table_end_x64(pe, at, 4, set()) == at + 8
    assert pc_scratch._table_end_x64(pe, at, 4, set(), {at + 4}) == at + 4


def test_set_compiler_everywhere_route_deduplicates_running_job_per_slug(tmp_path, monkeypatch):
    """Clicking Switch Compiler twice while a whole-game switch is already running returns the active job id
    instead of launching a second concurrent switch on the same project."""
    import threading

    from starlette.testclient import TestClient

    from decompnet.app import server as app_server
    from decompnet.app import window as app_window

    root = tmp_path / "proj"
    root.mkdir()
    net = RomNetwork(tmp_path / "app.db", tmp_path)
    with net.store.tx() as db:
        db.execute("INSERT INTO projects(slug,name,description,arch,big_endian,root,config) VALUES(?,?,?,?,?,?,?)",
                   ("p1", "P1", "", "x86", 0, str(root),
                    json.dumps({"kind": "fork", "platform": "pc", "ready": True, "compiler": "MSVC/14.16-x64"})))

    started, release = threading.Event(), threading.Event()
    calls = {"n": 0}

    def slow_switch(slug, tc, log=print):
        calls["n"] += 1
        started.set()
        release.wait(timeout=5)
        return {"switched": 0, "stayed": []}

    monkeypatch.setattr(net.forks, "set_compiler_everywhere", slow_switch)
    mcp, _, security, _ = app_server.build(net, tmp_path / ".decomp", 6474, "tok")
    app = mcp.streamable_http_app(transport_security=security, host="127.0.0.1")
    client = TestClient(app, base_url="http://127.0.0.1:6474")
    headers = {"User-Agent": f"{app_window.TOKEN_AGENT}tok", "X-Decomp": "1"}
    r1 = client.post("/api/compiler", json={"slug": "p1", "toolchain": "MSVC/14.16-x64"}, headers=headers)
    assert r1.status_code == 200 and started.wait(timeout=3)
    r2 = client.post("/api/compiler", json={"slug": "p1", "toolchain": "MSVC/14.16-x64"}, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["job"] == r1.json()["job"]
    release.set()
    assert calls["n"] == 1

