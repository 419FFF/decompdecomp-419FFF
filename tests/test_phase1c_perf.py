"""Offline tests for Phase 1C performance and correctness fixes:
- resetting functions.permuted when best_score improves + small-function permuter floor + skipping ROM
  progress.judging() on discarded permuter variants;
- single-baseline / single-restore try_recipes() batches + mtime/size-cached snapshot() input digests;
- ForkEngine compiler events on try_compiler/search_flags, indexed ForkEngine.similar(), and LRU _data_idx;
- parallel ROM search_flags() with deterministic tie-breaking.
"""

from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from decompnet import consoles
from decompnet.app import compile_tools, permute, saves
from decompnet.app.engine import RomNetwork
from decompnet.app.forkengine import DATA_INDEX_PROJECTS
from decompnet.forks.project import ForkProject
from decompnet.network import NetworkError
from decompnet.scoring import DiffResult

SOURCE = "int work(int x) { return x + 1; }\n"


# ---------------------------------------------------------------------------
# 1. Permuter: permuted=0 reset, small-function floor, skipped judging()
# ---------------------------------------------------------------------------

def _rom_project(tmp_path):
    net = RomNetwork(tmp_path / "app.db", tmp_path)
    cfg = {"kind": "rom", "platform": "n64", "rom": {"sha1": "demo"},
           "compiler": {"toolchain": "gcc-2.7.2-kmc", "flags": ["-G0", "-mips3", "-O2"]}}
    with net.store.tx() as db:
        pid = db.execute(
            "INSERT INTO projects(slug, name, root, config) VALUES('game', 'Game', ?, ?)",
            (str(tmp_path / "game"), json.dumps(cfg)),
        ).lastrowid
        db.execute("INSERT INTO context_versions(project_id, version, header, created_at, unit) VALUES(?, 1, '', 0, '')",
                   (pid,))
        db.execute(
            "INSERT INTO functions(project_id, name, vram, size, n_insns, status, unit, best_source, best_score, permuted) "
            "VALUES(?, 'f', 2147483648, 40, 10, 'open', '', ?, 500, ?)",
            (pid, SOURCE, permute.MAX_TURNS),
        )
    return net, pid


def test_improving_best_score_resets_permuted_turns(tmp_path):
    net, _ = _rom_project(tmp_path)
    agent, _ = net.local_agent("helper")
    proj = net.project_row("game")
    fn = net._function("f", "game")
    assert permute.Permuter(net).candidates(proj) == []

    # Non-improving attempts and best=False records never reset permuted.
    net._record(fn, agent, 500, SOURCE, 1)
    net._record(fn, agent, 600, SOURCE, 1)
    net._record(fn, agent, None, SOURCE, 1)
    net._record(fn, agent, 50, SOURCE, 1, best=False)
    assert net._function("f", "game")["permuted"] == permute.MAX_TURNS
    assert permute.Permuter(net).candidates(proj) == []

    # A strictly better best_score resets permuted to 0 so the function qualifies again.
    improved = "int work(int x) { return x + 2; }\n"
    net._record(fn, agent, 50, improved, 1)
    fresh = net._function("f", "game")
    assert fresh["best_score"] == 50 and fresh["permuted"] == 0
    assert [r["name"] for r in permute.Permuter(net).candidates(proj)] == ["f"]


def test_small_functions_within_floor_qualify_for_background_permutation(tmp_path):
    net, pid = _rom_project(tmp_path)
    with net.store.tx() as db:
        db.execute("DELETE FROM functions WHERE project_id=?", (pid,))
        rows = [
            # Small (10 insns -> 6% = 60, floor = 200): 200 qualifies, 201 does not.
            (pid, "small_in", 0x80001000, 40, 10, "open", "", SOURCE, 200, 0),
            (pid, "small_out", 0x80001040, 40, 10, "open", "", SOURCE, 201, 0),
            # Large (100 insns -> 6% = 600 > floor): 600 qualifies, 601 does not.
            (pid, "large_in", 0x80001100, 400, 100, "open", "", SOURCE, 600, 0),
            (pid, "large_out", 0x80001300, 400, 100, "open", "", SOURCE, 601, 0),
            # Zero instructions must never qualify or cause division by zero in ORDER BY.
            (pid, "empty_fn", 0x80001500, 0, 0, "open", "", SOURCE, 50, 0),
        ]
        db.executemany(
            "INSERT INTO functions(project_id, name, vram, size, n_insns, status, unit, best_source, best_score, permuted) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    proj = net.project_row("game")
    got = [r["name"] for r in permute.Permuter(net).candidates(proj)]
    # large_in (6% = 0.06) still ranks ahead of small_in (20% = 0.20).
    assert got == ["large_in", "small_in"]


def test_a_permuter_variant_is_scored_again_when_progress_changed_while_it_compiled(tmp_path, monkeypatch):
    """It was refused, and an improvement or a match with it."""
    net, _ = _rom_project(tmp_path)
    net.progress.sync("game", force=True)
    agent, _ = net.local_agent("permuter")
    compiles = []

    def compiled(*_):
        compiles.append(1)
        if len(compiles) == 1:
            net.progress.revisions["game"] = net.progress.revisions.get("game", 0) + 1
        return SimpleNamespace(ok=True, obj=object(), log="")

    monkeypatch.setattr(net, "_compile", compiled)
    monkeypatch.setattr(net, "_evaluate", lambda *_: (object(), None, []))
    monkeypatch.setattr(net, "_target_obj", lambda *_: object())
    monkeypatch.setattr("decompnet.scoring.diff", lambda *_: DiffResult(40, 1000, [], False))
    assert net.permuter._score(agent, net.project_row("game"), net._function("f", "game"), "better", 100, None) == 40
    assert len(compiles) == 2 and net._function("f", "game")["best_score"] == 40


def test_rom_permuter_score_skips_progress_judging_on_discarded_variants(tmp_path, monkeypatch):
    net, _ = _rom_project(tmp_path)
    net.progress.sync("game", force=True)
    proj = net.project_row("game")
    fn = net._function("f", "game")
    agent, _ = net.local_agent("permuter")

    judging_calls = []
    real_judging = net.progress.judging

    @contextmanager
    def counted_judging(slug):
        judging_calls.append(slug)
        with real_judging(slug):
            yield

    monkeypatch.setattr(net.progress, "judging", counted_judging)
    monkeypatch.setattr(net, "_evaluate", lambda *_: (object(), None, []))
    monkeypatch.setattr(net, "_target_obj", lambda *_: object())

    # 1. Compile failure: no progress.judging() call.
    monkeypatch.setattr(net, "_compile", lambda *_: SimpleNamespace(ok=False, obj=None, log="err"))
    assert net.permuter._score(agent, proj, fn, "bad", 100, None) is None
    assert judging_calls == []

    # 2. Compiled but non-improving (score >= best): no progress.judging() call.
    monkeypatch.setattr(net, "_compile", lambda *_: SimpleNamespace(ok=True, obj=object(), log=""))
    monkeypatch.setattr("decompnet.scoring.diff", lambda *_: DiffResult(100, 1000, [], False))
    assert net.permuter._score(agent, proj, fn, "same", 100, None) == 100
    assert judging_calls == []

    # 3. Strictly improving variant: enters progress.judging() once and records the new best.
    monkeypatch.setattr("decompnet.scoring.diff", lambda *_: DiffResult(40, 1000, [], False))
    assert net.permuter._score(agent, proj, fn, "better", 100, None) == 40
    assert judging_calls == ["game"]
    assert net._function("f", "game")["best_score"] == 40

    # 4. External disk edit made before scoring: judging() syncs it and advances revisions[slug], so _score
    #    re-compiles and re-scores that one variant inside judging() instead of dropping a valid improvement.
    folder = saves.default_folder(net, "game")
    manifest_path = folder / saves.MANIFEST

    def touch_instructions(text):
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        data["instructions"] = text
        manifest_path.write_text(json.dumps(data), encoding="utf-8")

    # 4a. If the synced progress breaks the re-compile, the variant is discarded and not recorded.
    touch_instructions("edit that breaks compile")
    compiles = [0]

    def fail_on_recompile(*_):
        compiles[0] += 1
        return SimpleNamespace(ok=compiles[0] == 1, obj=object() if compiles[0] == 1 else None, log="err")

    monkeypatch.setattr(net, "_compile", fail_on_recompile)
    monkeypatch.setattr("decompnet.scoring.diff", lambda *_: DiffResult(10, 1000, [], False))
    assert net.permuter._score(agent, proj, fn, "broken_after_sync", 40, None) is None
    assert compiles[0] == 2 and net._function("f", "game")["best_score"] == 40

    # 4b. If the synced progress changes the score so it no longer beats best, it is not recorded.
    touch_instructions("edit that worsens score")
    scores = iter([DiffResult(10, 1000, [], False), DiffResult(45, 1000, [], False)])
    monkeypatch.setattr(net, "_compile", lambda *_: SimpleNamespace(ok=True, obj=object(), log=""))
    monkeypatch.setattr("decompnet.scoring.diff", lambda *_: next(scores))
    assert net.permuter._score(agent, proj, fn, "worse_after_sync", 40, None) == 45
    assert net._function("f", "game")["best_score"] == 40

    # 4c. For a harmless edit (instructions only), re-compiling inside judging() still succeeds and records the match.
    touch_instructions("external contributor edit")
    compiles[0] = 0

    def succeed_compile(*_):
        compiles[0] += 1
        return SimpleNamespace(ok=True, obj=object(), log="")

    monkeypatch.setattr(net, "_compile", succeed_compile)
    monkeypatch.setattr("decompnet.scoring.diff", lambda *_: DiffResult(0, 1000, [], True))
    assert net.permuter._score(agent, proj, fn, "matched_after_sync", 40, None) == 0
    assert compiles[0] == 2
    fresh = net._function("f", "game")
    assert fresh["status"] == "matched" and fresh["best_score"] == 0 and fresh["matched_source"] == "matched_after_sync"


# ---------------------------------------------------------------------------
# 2. compile_tools: try_recipes build count (10 instead of 27) & snapshot cache
# ---------------------------------------------------------------------------

def _compile_rig(tmp_path, monkeypatch):
    net = RomNetwork(tmp_path / "app.db", tmp_path / "workspace")
    engine = net.forks
    root = tmp_path / "project"
    root.mkdir()
    path = root / "unit.c"
    path.write_text(SOURCE + "int neighbor(void) { return 4; }\n", encoding="utf-8")
    (root / "header.h").write_text("typedef int s32;\n", encoding="utf-8")
    (root / "config").mkdir()
    (root / "config/flags.json").write_text('{"opt": 2}\n', encoding="utf-8")
    (root / "tools").mkdir()
    (root / "tools/build.py").write_text("# build script\n", encoding="utf-8")
    base, target = root / "build/unit.o", root / "expected/unit.o"
    for obj in (base, target):
        obj.parent.mkdir()
        obj.write_bytes(b"original object")
    (root / "objdiff.json").write_text(json.dumps({
        "units": [{"name": "unit", "base_path": "build/unit.o", "target_path": "expected/unit.o",
                   "metadata": {"source_path": "unit.c"}}]
    }), encoding="utf-8")
    fp = ForkProject(root)
    unit = fp.unit("unit")
    proj = {"id": 1, "arch": "x86_64"}
    fn = {"id": 1, "project_id": 1, "name": "work", "unit": "unit", "status": "open", "best_score": 100, "n_insns": 5}
    with net.store.tx() as db:
        db.execute("INSERT INTO projects(id, slug, root, config) VALUES(1, 'test', ?, ?)",
                   (str(root), json.dumps({"kind": "fork", "platform": "pc"})))
        db.execute("INSERT INTO functions(id, project_id, name, n_insns, status, best_score) "
                   "VALUES(1, 1, 'work', 5, 'open', 100)")
    monkeypatch.setattr(net.progress, "sync", lambda *a, **k: False)
    engine.get = lambda slug: (proj, fp, {"platform": "pc"})
    engine._fn = lambda slug, name: fn
    engine._meta = lambda fn: {}
    engine._names = lambda meta, fn: ["work"]
    agent = SimpleNamespace(id=7, name="helper")
    state = SimpleNamespace(builds=0, diffs=0, fail_baseline=False, crash_on=None, match_token=None, placements=[])
    monkeypatch.setattr(fp, "linkable", lambda: False)

    def build(*args):
        state.builds += 1
        text = path.read_text(encoding="utf-8")
        if state.fail_baseline and "+ 1" in text:
            return False, "baseline error"
        base.write_bytes(text.encode())
        return True, ""

    def diff(*args):
        state.diffs += 1
        text = base.read_text(encoding="utf-8")
        if state.crash_on and state.crash_on in text:
            raise RuntimeError("boom in diff")
        if state.match_token and state.match_token in text:
            percent = 100
        elif "+ 5" in text:
            percent = 90
        else:
            percent = 80
        return SimpleNamespace(match_percent=percent, matched=percent == 100,
                               unit_scores={"work": percent, "neighbor": 100}, literals=[],
                               rows=[], render=lambda: "synthetic diff")

    def attempt(agent, slug, name, source):
        state.placements.append(source)
        _, after, out, _ = engine._place(proj, fp, unit, fn, source, ["work"])
        out.write_text(after, encoding="utf-8")
        return {"text": "ordinary keeping judge", "score": 0, "matched": True}

    engine._build_unit = build
    engine._build_all = build
    engine.attempt = attempt
    monkeypatch.setattr(fp, "diff", diff)
    return SimpleNamespace(net=net, engine=engine, root=root, path=path, base=base, fp=fp,
                           proj=proj, fn=fn, agent=agent, state=state)


def test_try_recipes_evaluates_eight_recipes_in_ten_builds(tmp_path, monkeypatch):
    rig = _compile_rig(tmp_path, monkeypatch)
    before = rig.path.read_bytes()
    rev = compile_tools.snapshot(rig.engine, "test", "work")[2]
    batch = [{"name": f"r{n}", "edits": [{"old": "+ 1", "new": f"+ {n}"}]} for n in range(2, 10)]

    out = compile_tools.try_recipes(rig.net, rig.agent, "test", "work", rev, batch, apply=False)
    assert "Best: r5" in out and "Preview only" in out
    # 1 baseline + 8 recipes + 1 restore = 10 builds (down from 27); 1 baseline + 8 recipes = 9 diffs (down from 18).
    assert rig.state.builds == 10 and rig.state.diffs == 9
    assert rig.path.read_bytes() == before and rig.base.read_bytes() == before.replace(b"\r\n", b"\n")
    assert rig.state.placements == []

    # Early exit when recipe #3 matches: 1 baseline + 3 recipes + 1 restore = 5 builds, 4 diffs.
    rig.state.builds = rig.state.diffs = 0
    rig.state.match_token = "+ 4"
    out = compile_tools.try_recipes(rig.net, rig.agent, "test", "work", rev, batch, apply=True)
    assert "Applying r4" in out and rig.state.builds == 5 and rig.state.diffs == 4
    assert rig.state.placements == [SOURCE.replace("+ 1", "+ 4")]


def test_try_recipes_restores_on_unexpected_error_and_rejects_inline_asm_without_building(tmp_path, monkeypatch):
    rig = _compile_rig(tmp_path, monkeypatch)
    before = rig.path.read_bytes()
    rev = compile_tools.snapshot(rig.engine, "test", "work")[2]

    # Inline assembly in any recipe is rejected before building the baseline.
    asm_batch = [{"name": "ok", "edits": [{"old": "+ 1", "new": "+ 2"}]},
                 {"name": "cheat", "edits": [{"old": "return x + 1;", "new": "__asm__(\"nop\"); return x;"}]}]
    with pytest.raises(NetworkError, match="Inline assembly"):
        compile_tools.try_recipes(rig.net, rig.agent, "test", "work", rev, asm_batch)
    assert rig.state.builds == 0 and rig.path.read_bytes() == before

    # Baseline build failure does no restore build and leaves source untouched.
    rig.state.fail_baseline = True
    out = compile_tools.try_recipes(rig.net, rig.agent, "test", "work", rev, [asm_batch[0]])
    assert "Baseline could not be judged" in out and rig.state.builds == 1 and rig.state.diffs == 0
    assert rig.path.read_bytes() == before

    # Unexpected exception mid-batch still restores the original source and object once.
    rig.state.fail_baseline = False
    rig.state.builds = rig.state.diffs = 0
    rig.state.crash_on = "+ 3"
    two = [{"name": "r2", "edits": [{"old": "+ 1", "new": "+ 2"}]},
           {"name": "r3", "edits": [{"old": "+ 1", "new": "+ 3"}]}]
    with pytest.raises(RuntimeError, match="boom in diff"):
        compile_tools.try_recipes(rig.net, rig.agent, "test", "work", rev, two)
    assert rig.state.builds == 4  # 1 baseline + r2 + r3 + 1 restore
    assert rig.path.read_bytes() == before and rig.base.read_bytes() == before.replace(b"\r\n", b"\n")


def test_snapshot_caches_stable_input_hashes_and_guards_racy_writes(tmp_path, monkeypatch):
    rig = _compile_rig(tmp_path, monkeypatch)
    # Age every file past the 2 s racy window so they are eligible for caching.
    old_time = time.time() - 60
    for p in rig.root.rglob("*"):
        if p.is_file():
            os.utime(p, (old_time, old_time))

    compile_tools._hash_cache.clear()
    reads = []
    real_read = compile_tools._read

    def tracked_read(path, limit=compile_tools.MAX_INPUTS):
        reads.append(path.resolve())
        return real_read(path, limit)

    monkeypatch.setattr(compile_tools, "_read", tracked_read)

    # First call populates cache by reading all input files.
    _, _, rev1 = compile_tools.snapshot(rig.engine, "test", "work")
    header = (rig.root / "header.h").resolve()
    config = (rig.root / "config/flags.json").resolve()
    tool = (rig.root / "tools/build.py").resolve()
    assert {header, config, tool} <= set(reads)

    # Second call hits cache for every unchanged input file (only unit.c is read to extract the definition).
    reads.clear()
    _, _, rev2 = compile_tools.snapshot(rig.engine, "test", "work")
    assert rev2 == rev1
    assert reads == [rig.path.resolve()]

    # Concurrent calls from multiple threads share the cache safely and agree on the digest.
    reads.clear()
    with ThreadPoolExecutor(max_workers=4) as pool:
        revs = list(pool.map(lambda _: compile_tools.snapshot(rig.engine, "test", "work")[2], range(8)))
    assert set(revs) == {rev1}
    assert set(reads) == {rig.path.resolve()}

    # Modifying a cached file invalidates only that file's entry.
    reads.clear()
    (rig.root / "header.h").write_text("typedef long s32;\n", encoding="utf-8")
    os.utime(rig.root / "header.h", (old_time + 10, old_time + 10))
    _, _, rev3 = compile_tools.snapshot(rig.engine, "test", "work")
    assert rev3 != rev1
    assert set(reads) == {rig.path.resolve(), header}

    # Racy same-size overwrite within the same timestamp tick is NOT served from cache.
    racy = rig.root / "racy.h"
    racy.write_text("int a = 1;\n", encoding="utf-8")
    st_before = racy.stat()
    _, _, rev_a = compile_tools.snapshot(rig.engine, "test", "work")
    racy.write_text("int a = 2;\n", encoding="utf-8")
    os.utime(racy, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))  # simulate same filesystem clock tick
    _, _, rev_b = compile_tools.snapshot(rig.engine, "test", "work")
    assert rev_b != rev_a

    # Cached entries still respect MAX_INPUTS.
    monkeypatch.setattr(compile_tools, "MAX_INPUTS", 20)
    with pytest.raises(NetworkError, match="too large"):
        compile_tools.snapshot(rig.engine, "test", "work")


# ---------------------------------------------------------------------------
# 3. ForkEngine: compiler events, indexed similar(), bounded LRU _data_idx
# ---------------------------------------------------------------------------

def _fork_compiler_rig(tmp_path, monkeypatch):
    net = RomNetwork(tmp_path / "app.db", tmp_path / "workspace")
    root = tmp_path / "fork"
    root.mkdir()
    src = root / "src/unit.c"
    src.parent.mkdir()
    src.write_text("void fn_a(void) {}\nvoid fn_b(void) {}\n", encoding="utf-8")
    (root / "objdiff.json").write_text(json.dumps({
        "units": [{"name": "unit", "base_path": "build/unit.o", "target_path": "expected/unit.o",
                   "metadata": {"source_path": "src/unit.c"}}]
    }), encoding="utf-8")
    with net.store.tx() as db:
        pid = db.execute(
            "INSERT INTO projects(slug, name, root, config) VALUES('proj', 'Proj', ?, ?)",
            (str(root), json.dumps({"kind": "fork", "platform": "fake-fork", "ready": True})),
        ).lastrowid
        db.execute(
            "INSERT INTO functions(project_id, name, unit, size, n_insns, status, meta) "
            "VALUES(?, 'fn_a', 'unit', 16, 4, 'open', ?)",
            (pid, json.dumps({"symbol": "fn_a"})),
        )
        db.execute(
            "INSERT INTO functions(project_id, name, unit, size, n_insns, status, meta) "
            "VALUES(?, 'fn_b', 'unit', 40, 10, 'open', ?)",
            (pid, json.dumps({"symbol": "fn_b"})),
        )
    fp = ForkProject(root)
    proj = net.project_row("proj")
    cfg = net.cfg(proj)
    state = SimpleNamespace(compiler="cc-1", flags=["/O2"], match_when=None, commits=[])

    fake_console = SimpleNamespace(
        file_compiler=lambda fp_, src_: state.compiler,
        project_compilers=lambda fp_: [SimpleNamespace(id="cc-1"), SimpleNamespace(id="cc-2")],
        set_file_compiler=lambda fp_, src_, c: (setattr(state, "compiler", c) or "config/compilers.json"),
        file_flags=lambda fp_, src_: list(state.flags),
        flag_variants=lambda own, fp_, src_, named="": [list(own), [*own, "/Oy-"]],
        set_file_flags=lambda fp_, src_, fl: (setattr(state, "flags", list(fl)) or "config/flags.json"),
    )
    monkeypatch.setattr(consoles, "get", lambda _platform: fake_console)
    monkeypatch.setattr(net.forks, "work", lambda slug: (proj, fp, cfg))
    monkeypatch.setattr(net.forks, "_baseline", lambda *a, **k: ({}, None))
    monkeypatch.setattr(net.forks, "_build_unit", lambda *a, **k: (True, ""))
    monkeypatch.setattr(net.forks, "_commit", lambda p, f, rel, msg: state.commits.append((rel, msg)))
    monkeypatch.setattr(fp, "save", lambda paths: fp)
    monkeypatch.setattr(net.filecompilers, "tried", lambda *a, **k: None)

    def fake_attempt(agent, slug, function, source, keep=False, quiet=0, config=()):
        matched = (state.match_when == ("compiler", state.compiler)
                   or state.match_when == ("flags", tuple(state.flags)))
        return {"matched": matched, "score": 0 if matched else 50, "text": "matched" if matched else "diff"}

    monkeypatch.setattr(net.forks, "_attempt", fake_attempt)
    return net, pid, state


def test_fork_try_compiler_and_search_flags_emit_compiler_event_and_clear_cooldown(tmp_path, monkeypatch):
    from decompnet.network import RELEASE_COOLDOWN

    net, pid, state = _fork_compiler_rig(tmp_path, monkeypatch)
    agent1, _ = net.local_agent("claude-opus-4-1")
    agent2, _ = net.local_agent("claude-opus-4-2")
    other_family, _ = net.local_agent("gemini-3-1")

    # Give fn_b an abandon from an unrelated model family so fn_a (smaller) beats fn_b once kin cooldown clears.
    assert net.claim_row(other_family, "proj", "fn_b")["name"] == "fn_b"
    net.release(other_family, "fn_b", "tried by other family", "proj")

    def backdate_releases():
        # Move releases past the short global RELEASE_COOLDOWN so only the model-family cooldown holds fn_a back.
        with net.store.tx() as db:
            db.execute("UPDATE events SET created_at=? WHERE project_id=? AND kind='release'",
                       (time.time() - RELEASE_COOLDOWN - 60, pid))

    # Agent 1 claims and releases fn_a -> same model family (agent2) gets fn_b while model-family cooldown holds.
    assert net.claim_row(agent1, "proj", "fn_a")["name"] == "fn_a"
    net.release(agent1, "fn_a", "wrong compiler", "proj")
    backdate_releases()
    claimed = net.claim_row(agent2, "proj")
    assert claimed["name"] == "fn_b"
    with net.store.tx() as db:
        db.execute("DELETE FROM claims")

    # A non-matching try_compiler emits no compiler event and restores the original compiler.
    gen_before = net._generation.get(pid, 0)
    state.match_when = None
    out = net.forks.try_compiler(agent1, "proj", "fn_b", "cc-2", source="void fn_b(void) {}")
    assert "stays with cc-1" in out and state.compiler == "cc-1"
    assert net.store.all("SELECT * FROM events WHERE project_id=? AND kind='compiler'", pid) == []
    assert net._generation.get(pid, 0) == gen_before

    # A matching try_compiler emits a "compiler" event, bumps generation, and clears model-family cooldown.
    state.match_when = ("compiler", "cc-2")
    out = net.forks.try_compiler(agent1, "proj", "fn_b", "cc-2", source="void fn_b(void) {}")
    assert "built with cc-2 from now on" in out
    events = net.store.all("SELECT kind, detail, agent_id FROM events WHERE project_id=? AND kind='compiler'", pid)
    assert len(events) == 1 and "cc-2" in events[0]["detail"] and events[0]["agent_id"] == agent1.id
    assert net._generation.get(pid, 0) > gen_before
    # Model-family cooldown is now cleared: agent2 gets the smaller fn_a first again!
    assert net.claim_row(agent2, "proj")["name"] == "fn_a"
    with net.store.tx() as db:
        db.execute("DELETE FROM claims")

    # Re-release fn_a (and equalize abandons on fn_b) to test search_flags clearing the cooldown too.
    assert net.claim_row(other_family, "proj", "fn_b")["name"] == "fn_b"
    net.release(other_family, "fn_b", "tried again", "proj")
    assert net.claim_row(agent1, "proj", "fn_a")["name"] == "fn_a"
    net.release(agent1, "fn_a", "wrong flags", "proj")
    with net.store.tx() as db:
        # Place the releases after the earlier compiler event, still older than RELEASE_COOLDOWN.
        past = time.time() - RELEASE_COOLDOWN - 60
        db.execute("UPDATE events SET created_at=? WHERE project_id=? AND kind='compiler'", (past - 10, pid))
        db.execute("UPDATE events SET created_at=? WHERE project_id=? AND kind='release'", (past, pid))
    assert net.claim_row(agent2, "proj")["name"] == "fn_b"
    with net.store.tx() as db:
        db.execute("DELETE FROM claims")

    # A non-matching search_flags emits no new compiler event.
    state.match_when = None
    out = net.forks.search_flags(agent1, "proj", "fn_b", source="void fn_b(void) {}")
    assert "none matches" in out and state.flags == ["/O2"]
    assert len(net.store.all("SELECT * FROM events WHERE project_id=? AND kind='compiler'", pid)) == 1

    # A matching search_flags emits a "compiler" event, bumps generation, and clears cooldown.
    gen_before = net._generation.get(pid, 0)
    state.match_when = ("flags", ("/O2", "/Oy-"))
    out = net.forks.search_flags(agent1, "proj", "fn_b", source="void fn_b(void) {}")
    assert "built with them from now on" in out
    events = net.store.all("SELECT kind, detail FROM events WHERE project_id=? AND kind='compiler' ORDER BY id", pid)
    assert len(events) == 2 and "/Oy-" in events[-1]["detail"]
    assert net._generation.get(pid, 0) > gen_before
    assert net.claim_row(agent2, "proj")["name"] == "fn_a"


def test_fork_compiler_and_flag_switch_still_bump_generation_if_commit_raises(tmp_path, monkeypatch):
    net, pid, state = _fork_compiler_rig(tmp_path, monkeypatch)
    agent, _ = net.local_agent("helper")

    def boom(*_args, **_kwargs):
        raise NetworkError("git commit failed")

    monkeypatch.setattr(net.forks, "_commit", boom)

    # try_compiler: kept is already set when _commit raises, so the new compiler stays and generation must bump.
    gen_before = net._generation.get(pid, 0)
    state.match_when = ("compiler", "cc-2")
    with pytest.raises(NetworkError, match="git commit failed"):
        net.forks.try_compiler(agent, "proj", "fn_b", "cc-2", source="void fn_b(void) {}")
    assert state.compiler == "cc-2"
    assert net._generation.get(pid, 0) > gen_before
    assert net.store.all("SELECT * FROM events WHERE project_id=? AND kind='compiler'", pid) == []

    # search_flags: same ordering guarantee when _commit raises after switching flags.
    gen_before = net._generation.get(pid, 0)
    state.match_when = ("flags", ("/O2", "/Oy-"))
    with pytest.raises(NetworkError, match="git commit failed"):
        net.forks.search_flags(agent, "proj", "fn_b", source="void fn_b(void) {}")
    assert state.flags == ["/O2", "/Oy-"]
    assert net._generation.get(pid, 0) > gen_before
    assert net.store.all("SELECT * FROM events WHERE project_id=? AND kind='compiler'", pid) == []


def test_fork_similar_queries_only_top_ranked_rows_not_whole_table(tmp_path):
    net = RomNetwork(tmp_path / "app.db", tmp_path / "workspace")
    root = tmp_path / "fork"
    root.mkdir()
    units = [{"name": f"unit_{i}", "base_path": f"build/u{i}.o", "target_path": f"expected/u{i}.o",
              "metadata": {"source_path": f"src/u{i}.c"}} for i in range(20)]
    (root / "objdiff.json").write_text(json.dumps({"units": units}), encoding="utf-8")
    with net.store.tx() as db:
        pid = db.execute(
            "INSERT INTO projects(slug, name, root, config) VALUES('big', 'Big', ?, ?)",
            (str(root), json.dumps({"kind": "fork", "platform": "gc", "ready": True})),
        ).lastrowid
        rows = []
        for u in range(20):
            for j in range(10):
                sym = f"fn_{u}_{j}"
                name = sym
                status = "open"
                meta = json.dumps({"symbol": sym})
                if u == 1 and j == 0:
                    status = "matched"
                elif u == 19 and j == 0:
                    # Disambiguated name != symbol (e.g. duplicate symbol across units)
                    sym = "shared_helper"
                    name = "shared_helper@unit_19"
                    status = "matched"
                    meta = json.dumps({"symbol": sym})
                elif u == 18 and j == 0:
                    meta = "{not json"  # malformed meta must not break json_extract
                rows.append((pid, name, f"unit_{u}", 32, 8, status, meta))
        db.executemany(
            "INSERT INTO functions(project_id, name, unit, size, n_insns, status, meta) VALUES(?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    fp = ForkProject(root)
    proj = net.project_row("big")
    target0 = root / "expected/u0.o"
    target0.parent.mkdir(parents=True, exist_ok=True)
    target0.write_bytes(b"obj")
    mtime0 = target0.stat().st_mtime
    target_ops = ["lwz", "addi", "cmpwi", "beq", "stw", "mr", "bl", "blr"]
    other_ops = ["fadd", "fmul", "fsub", "stfs", "lfs", "fmr", "fcmpu", "blr"]
    idx = {}
    for u in range(20):
        ops_map = {}
        for j in range(10):
            sym = "shared_helper" if (u == 19 and j == 0) else f"fn_{u}_{j}"
            if (u, j) in ((0, 0), (1, 0), (19, 0)):
                ops_map[sym] = list(target_ops)
            elif (u, j) == (2, 0):
                ops_map[sym] = [*target_ops[:-1], "nop"]
            else:
                ops_map[sym] = list(other_ops)
        idx[f"unit_{u}"] = {"mtime": mtime0 if u == 0 else 0, "order": list(ops_map), "ops": ops_map}
    net.forks._index[pid] = idx

    queries = []
    real_all = net.store.all

    def tracked_all(sql, *args, **kwargs):
        queries.append(sql)
        return real_all(sql, *args, **kwargs)

    net.store.all = tracked_all
    fn = net._function("fn_0_0", "big")
    hits = net.forks.similar(proj, fp, fn, top=3)

    names = [r["name"] for r, _ in hits]
    # Matched identical hits come first (including disambiguated shared_helper@unit_19), then open near match.
    assert set(names[:2]) == {"fn_1_0", "shared_helper@unit_19"}
    assert names[2] == "fn_2_0"
    # Every SQL query on functions must be scoped by name IN (...) or unit IN (...), never a full project scan.
    fn_queries = [q for q in queries if "FROM functions" in q]
    assert fn_queries and all("name IN (" in q or "unit IN (" in q for q in fn_queries), fn_queries

    # Empty candidate set skips SQL completely.
    queries.clear()
    net.forks._index[pid] = {"unit_0": {"mtime": mtime0, "order": ["fn_0_0"], "ops": {"fn_0_0": target_ops}}}
    assert net.forks.similar(proj, fp, fn, top=3) == []
    assert [q for q in queries if "FROM functions" in q] == []


def test_data_index_uses_bounded_lru_across_projects(tmp_path):
    net = RomNetwork(tmp_path / "app.db", tmp_path / "workspace")
    engine = net.forks

    def make_proj(pid):
        root = tmp_path / f"p{pid}"
        root.mkdir()
        (root / "objdiff.json").write_text('{"units": []}', encoding="utf-8")
        calls = [0]

        class FakeFP:
            def __init__(self, r):
                self.root = r

            def units(self):
                calls[0] += 1
                return []

        return {"id": pid}, FakeFP(root), calls

    projs = [make_proj(i) for i in range(1, DATA_INDEX_PROJECTS + 2)]

    # Alternating between two projects never rebuilds either data index.
    for _ in range(4):
        engine._data_index(projs[0][0], projs[0][1])
        engine._data_index(projs[1][0], projs[1][1])
    assert projs[0][2][0] == 1 and projs[1][2][0] == 1

    # Fill the LRU to DATA_INDEX_PROJECTS (4), touch project 1 so project 2 is LRU, then add project 5.
    engine._data_index(projs[2][0], projs[2][1])
    engine._data_index(projs[3][0], projs[3][1])
    engine._data_index(projs[0][0], projs[0][1])  # refreshes project 1; project 2 is now oldest
    engine._data_index(projs[4][0], projs[4][1])  # evicts project 2
    assert len(engine._data_idx) == DATA_INDEX_PROJECTS
    assert set(engine._data_idx) == {1, 3, 4, 5}

    # Cached projects (1, 3, 4, 5) stay hits; evicted project 2 rebuilds once.
    for i in (0, 2, 3, 4):
        engine._data_index(projs[i][0], projs[i][1])
    assert [projs[i][2][0] for i in (0, 2, 3, 4)] == [1, 1, 1, 1]
    engine._data_index(projs[1][0], projs[1][1])
    assert projs[1][2][0] == 2

    # Updating objdiff.json mtime invalidates only that project's entry in place.
    objdiff_path = projs[0][1].root / "objdiff.json"
    st = objdiff_path.stat()
    os.utime(objdiff_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    engine._data_index(projs[0][0], projs[0][1])
    assert projs[0][2][0] == 2 and len(engine._data_idx) == DATA_INDEX_PROJECTS


# ---------------------------------------------------------------------------
# 4. Parallel ROM search_flags() with deterministic ordering
# ---------------------------------------------------------------------------

def test_rom_search_flags_runs_variants_in_parallel_with_deterministic_order(tmp_path, monkeypatch):
    net, _ = _rom_project(tmp_path)
    agent, _ = net.local_agent("helper")
    lock = threading.Lock()
    active = peak = 0
    seen_threads = set()
    rangecheck_calls = []
    monkeypatch.setattr(net.rangechecks, "tried", lambda *a: rangecheck_calls.append(a))

    # Earlier variants sleep longer so completion order is reversed relative to `variants` order.
    def fake_judge(proj, fn, tc, flags, source):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            seen_threads.add(threading.get_ident())
        try:
            if "-O2" in flags and "-G0" in flags and "-fno-strength-reduce" not in flags and "-fno-schedule-insns" not in flags:
                time.sleep(0.06)
                return False, DiffResult(50, 1000, [], False), ""
            if "-O1" in flags:
                time.sleep(0.05)
                return True, DiffResult(0, 1000, [], True), ""  # exact match
            if "-O3" in flags:
                time.sleep(0.01)
                return False, DiffResult(50, 1000, [], False), ""  # ties base at score 50
            if "-Os" in flags:
                return False, None, "compile error"  # failed variant is skipped
            time.sleep(0.03)
            return False, DiffResult(80, 1000, [], False), ""
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(net, "_judge_with", fake_judge)
    monkeypatch.setattr(os, "cpu_count", lambda: 4)

    out = net.search_flags(agent, "game", "f")
    assert peak >= 2 and len(seen_threads) >= 2
    assert "It MATCHES with -G0 -mips3 -O1." in out
    assert len(rangecheck_calls) == 1 and rangecheck_calls[0][3] == ["-G0", "-mips3", "-O1"]
    # Deterministic tie-breaking: base (-O2) precedes -O3 at tied score 50 even though -O3 finished first.
    lines = [ln for ln in out.splitlines() if ln.startswith("- score")]
    idx_base = next(i for i, ln in enumerate(lines) if "the project's flags" in ln)
    idx_o3 = next(i for i, ln in enumerate(lines) if "-O3" in ln)
    assert idx_base < idx_o3

    # When base ties at score 0 with another variant, base stays first and no switch is suggested.
    rangecheck_calls.clear()
    def tie_at_zero(proj, fn, tc, flags, source):
        if "-O2" in flags and "-G0" in flags and len(flags) == 3:
            time.sleep(0.04)  # finishes AFTER -O1
            return True, DiffResult(0, 1000, [], True), ""
        if "-O1" in flags:
            return True, DiffResult(0, 1000, [], True), ""
        return False, DiffResult(20, 1000, [], False), ""

    monkeypatch.setattr(net, "_judge_with", tie_at_zero)
    out = net.search_flags(agent, "game", "f")
    assert "The flags aren't the problem" in out and "It MATCHES with" not in out and not rangecheck_calls

    # All variants failing to compile returns the exact error message.
    monkeypatch.setattr(net, "_judge_with", lambda *a: (False, None, "err"))
    out = net.search_flags(agent, "game", "f")
    assert "doesn't compile with any of its flag variants" in out
