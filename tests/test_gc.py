"""GameCube from scratch: a dtk-template project generated for the user's game, worked on like a fork.

Demo Quest GC (projects/demo-gc) is built like a GameCube game: CodeWarrior 1.3.2, linked by CodeWarrior's linker
with the standard DOL layout. Importing it must produce a project that rebuilds the program byte for byte, and
agents' C must be judged by the project's own build and objdiff. CodeWarrior is proprietary, so this runs only
where the `mwcc` toolchain was installed with its license accepted.
"""

import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from elftools.elf.elffile import ELFFile

from decompnet import toolchains
from decompnet.app.engine import RomNetwork
from decompnet.forks import csource

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "projects" / "demo-gc"
DOL, ELF = DEMO / "build" / "main.dol", DEMO / "build" / "demoq_gc.elf"
GAME = ROOT / "projects" / "demo-n64" / "original" / "game.c"

pytestmark = pytest.mark.skipif(
    any(toolchains.installed(t) is None for t in ("mwcc", "dtk", "gc-wii-binutils", "objdiff-cli", "sjiswrap", "dtk-template"))
    or (sys.platform != "win32" and toolchains.get("wibo").supported and toolchains.installed("wibo") is None),
    reason="needs CodeWarrior (mwcc, proprietary) and the GameCube toolbelt")


@pytest.fixture(scope="module")
def gc(tmp_path_factory):
    if not DOL.exists():
        subprocess.run([sys.executable, str(DEMO / "build.py")], check=True)
    work = tmp_path_factory.mktemp("gc")
    net = RomNetwork(work / "app.db", work)
    slug = net.import_rom(DOL, confirmed=True, log=lambda *_: None)
    return net, slug


def test_project_rebuilds_the_program(gc):
    net, slug = gc
    ov = net.overview(slug)
    assert ov["kind"] == "fork" and ov["origin"] == "scratch" and ov["platform"] == "gc" and ov["ready"]
    assert ov["functions"] > 80
    root = Path(net.project_row(slug)["root"])
    res = subprocess.run([str(Path(sys.executable).parent / "ninja")], cwd=root, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout[-2000:]
    files = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True).stdout.split()
    assert files and not [f for f in files if f.startswith(("orig/", "build/"))]


def test_agents_match_functions(gc):
    net, slug = gc
    syms = {s.name: s["st_value"] for s in ELFFile(open(ELF, "rb")).get_section_by_name(".symtab").iter_symbols()}
    agent, _ = net.local_agent("gc-agent")
    source = GAME.read_text()
    for name in ("clamp_s32", "abs_s32", "lerp"):
        auto = f"fn_{syms[name]:08X}"
        code = csource.get(source, name).replace(name + "(", auto + "(", 1).replace("f32", "float")
        res = net.attempt(agent, auto, code, slug)
        assert res["matched"], res["text"]
    wrong = net.attempt(agent, f"fn_{syms['player_take_damage']:08X}", f"void fn_{syms['player_take_damage']:08X}(int a) {{ }}", slug)
    assert not wrong["matched"]
    net.release(agent, f"fn_{syms['player_take_damage']:08X}", "", slug)
    root = Path(net.project_row(slug)["root"])
    assert "Match fn_" in subprocess.run(["git", "log", "--oneline"], cwd=root, capture_output=True, text=True).stdout


def test_a_file_is_split_and_its_match_moves_along(gc):
    """split_file: the matched function and what follows it go to a new file; the game still builds identically
    and the match still counts (it runs after test_agents_match_functions)."""
    net, slug = gc
    syms = {s.name: s["st_value"] for s in ELFFile(open(ELF, "rb")).get_section_by_name(".symtab").iter_symbols()}
    fp = net.forks.get(slug)[1]
    at = syms["clamp_s32"]
    name = f"fn_{at:08X}"
    assert net._function(name, slug)["status"] == "matched"
    old = net.forks.file_status(slug, name).splitlines()[0][3:]
    agent, _ = net.local_agent("gc-splitter")
    out = net.forks.split_file(agent, slug, old, f"0x{at:X}")
    assert out.startswith("✅"), out
    new = f"src/auto/text_{at:08X}.c"
    assert (fp.root / new).exists() and f"{name}(" in (fp.root / new).read_text()
    assert f"{name}(" not in (fp.root / old).read_text()
    assert net._function(name, slug)["status"] == "matched"
    assert net.forks.file_status(slug, name).startswith(f"## {new}")
    assert fp.verify()[0]
    assert "Split text_" in fp.git("log", "--format=%s", "-1")[1]


def test_code_without_a_file_gets_one(gc):
    """start_files: a stretch of code no file covers (here: a split file taken out again) gets a source file, the
    game still builds identically, and its functions can be worked on again."""
    net, slug = gc
    fp = net.forks.get(slug)[1]
    proj = net.project_row(slug)
    cfg = json.loads(proj["config"])
    asm_only = net.store.one("SELECT COUNT(*) n FROM functions WHERE project_id=? AND status='nosource'", proj["id"])["n"]
    from decompnet.forks import dtksplits

    mod = dtksplits.modules(fp.root, cfg["version"])["main"]
    sp = dtksplits.Splits.parse(mod.splits.read_text())
    gone = sp.files.pop()  # the last file: its code becomes an auto unit
    mod.splits.write_text(sp.render())
    conf = fp.root / "configure.py"
    conf.write_text(re.sub(rf'\s*Object\(NonMatching, "{re.escape(gone.name)}"\),', "", conf.read_text()))
    (fp.root / "src" / gone.name).unlink()
    assert fp.verify()[0]
    net.forks.check(slug, log=lambda *_: None)
    pid = proj["id"]
    assert net.store.one("SELECT COUNT(*) n FROM functions WHERE project_id=? AND status='nosource'", pid)["n"] > asm_only
    total = net.store.one("SELECT COUNT(*) n FROM functions WHERE project_id=?", pid)["n"]
    net._update_cfg(slug, lambda c: c.pop("uncovered", None))  # measured by a decompdecomp before 0.9.0
    assert net.forks.overview(slug)["uncovered"]["functions"] > 0  # the overview still offers the files
    plan = net.forks.code_without_files(slug, fp.report())
    assert [x[1] for x in plan["split"]] == [gone.name], plan
    res = net.forks.start_files(slug, log=lambda *_: None)
    assert res["split"] == [gone.name] and res["functions"] > 0, res
    assert (fp.root / "src" / gone.name).exists() and fp.verify()[0]
    # (the start-up code in .init stays assembly: it's hand-written)
    assert net.store.one("SELECT COUNT(*) n FROM functions WHERE project_id=? AND status='nosource'", pid)["n"] == asm_only
    assert net.store.one("SELECT COUNT(*) n FROM functions WHERE project_id=?", pid)["n"] == total


def test_autopilot_matches_from_machine_drafts(gc):
    """Drop a game, and before any agent: every function's machine draft is built and judged by the project's own
    build and objdiff. What matches is committed; what doesn't is kept as the best attempt, and the source file
    stays as it was."""
    net, slug = gc
    if toolchains.installed("m2c") is None:
        pytest.skip("needs m2c")
    proj = net.project_row(slug)
    root = Path(proj["root"])
    ids = net.forks.autopilot_prepare(slug)
    assert "M2C_DEFINES" in (root / "include" / "common.h").read_text()
    agent, _ = net.local_agent("autopilot")
    outcomes = {}
    for fid in ids[:25]:
        outcomes[fid] = net.forks.autopilot_one(agent, proj, fid)
    print(sorted(outcomes.values()))
    assert "match" in outcomes.values()
    assert subprocess.run(["git", "status", "--porcelain", "src"], cwd=root, capture_output=True, text=True).stdout == ""
    log = subprocess.run(["git", "log", "--format=%s"], cwd=root, capture_output=True, text=True).stdout
    assert "Match " in log
    tried = [fid for fid, o in outcomes.items() if o in ("near", "far")]
    if tried:  # a draft that didn't match is the function's best attempt, for the agents that come after
        row = net.store.one("SELECT best_agent_id, status FROM functions WHERE id=?", tried[0])
        assert row["status"] == "open" and row["best_agent_id"] == agent.id


@pytest.fixture(scope="module")
def linked(gc, tmp_path_factory):
    """A project of its own, with checksum_save matched in a file of its own that's linked into the game (the
    linker drops a function nothing calls, so not clamp_s32)."""
    work = tmp_path_factory.mktemp("linked")
    net = RomNetwork(work / "app.db", work)
    slug = net.import_rom(DOL, confirmed=True, log=lambda *_: None)
    syms = sorted((s["st_value"], s.name) for s in ELFFile(open(ELF, "rb")).get_section_by_name(".symtab").iter_symbols()
                  if s["st_info"]["type"] == "STT_FUNC")
    at = next(a for a, name in syms if name == "checksum_save")
    agent, _ = net.local_agent("gc-saver")
    for start in (min(a for a, _ in syms if a > at), at):  # (what follows it first: then it's alone in its file)
        old = net.forks.file_status(slug, f"fn_{start:08X}").splitlines()[0][3:]
        assert net.forks.split_file(agent, slug, old, f"0x{start:X}").startswith("✅")
    name = f"fn_{at:08X}"
    code = csource.get(GAME.read_text(), "checksum_save").replace("checksum_save(", name + "(", 1)
    assert net.attempt(agent, name, code, slug)["matched"]
    net.forks.link(slug, log=lambda *_: None)
    fp = net.forks.get(slug)[1]
    path = fp.root / f"src/auto/text_{at:08X}.c"
    assert fp.unit(net._function(name, slug)["unit"]).complete and fp.verify()[0]
    return net, slug, agent, fp, path, name, code


def _saves_during(monkeypatch, owner, method, path, text, when=lambda n: n == 1, delay=0.02):
    """An editor's save of `path` while the `when`th real run of `method` is under way."""
    real, runs, saved = getattr(owner, method), [], []

    def run(*args, **kwargs):
        runs.append(1)
        if not when(len(runs)):
            return real(*args, **kwargs)
        editor = threading.Timer(delay, lambda: saved.append(path.write_text(text)))
        editor.start()
        try:
            return real(*args, **kwargs)
        finally:
            editor.join()

    monkeypatch.setattr(owner, method, run)
    return saved


@pytest.mark.parametrize("during", ["baseline", "compile", "question", "rebuild", "game", "edit", "header baseline", "header build", "header game",
                                    "header report", "header undone", "header again"])
def test_an_editors_save_during_a_real_build_is_kept(linked, monkeypatch, during):
    """CodeWarrior, the project's ninja, its checksum and objdiff, with a save in the middle of each of their runs."""
    from decompnet.forks.project import ForkProject
    from decompnet.network import NetworkError

    net, slug, agent, fp, path, name, code = linked
    header = fp.root / "include" / "common.h"
    target = header if during.startswith("header") else path
    before, head = path.read_text(), fp.git("rev-parse", "HEAD")[1]
    other, other_status = net.store.one("SELECT id, status FROM functions WHERE status='open' LIMIT 1"), "open"
    try:
        if during in ("question", "rebuild"):  # (the build has to be asked whether it reads this branch)
            at = before.index("u32 fn_")
            path.write_text(f"{before[:at]}#ifndef _WIN32\n{before[at:]}#endif\n")
            assert "_WIN32" in path.read_text()
        net.forks.work(slug)  # (its copy is made first: a save during that is part of the project)
        net.forks._scores.clear()  # (so the file is built as it is first)
        theirs = target.read_text() + "\n/* typed in an editor */\n"
        if during in ("header undone", "header again"):  # the database has a match the tree doesn't: measured without it
            with net.store.tx() as db:
                db.execute("UPDATE functions SET status='matched' WHERE id=?", (other["id"],))
        owner, method, nth = {"baseline": (net.forks, "_build_unit", 1), "compile": (net.forks, "_build_unit", 2),
                              "question": (net.forks, "_build_unit", 3), "rebuild": (net.forks, "_build_unit", 4), "game": (ForkProject, "verify", 1),
                              "edit": (ForkProject, "verify", 1), "header baseline": (net.forks, "_build_all", 1),
                              "header build": (net.forks, "_build_all", 2),
                              "header game": (ForkProject, "verify", 2), "header report": (ForkProject, "report", 1),
                              "header undone": (net.forks, "_build_all", 3),
                              "header again": (net.forks, "_build_all", 4)}[during]
        saved = _saves_during(monkeypatch, owner, method, target, theirs, lambda n: n == nth)
        with pytest.raises(NetworkError, match=target.name + " was changed in the project"):
            if during.startswith("header"):
                net.forks.edit_file(agent, slug, "include/common.h", "", "#define NOT_THEIRS 1")
            elif during == "edit":
                net.forks.edit_file(agent, slug, path.relative_to(fp.root).as_posix(), "", "/* the agent's */")
            else:
                net.attempt(agent, name, code.replace("{", "{ /* tidier */", 1), slug)
        assert saved and target.read_text() == theirs
        assert fp.git("rev-parse", "HEAD")[1] == head  # nothing was committed as the agent's
    finally:
        monkeypatch.undo()
        with net.store.tx() as db:
            db.execute("UPDATE functions SET status=? WHERE id=?", (other_status, other["id"]))
        fp.git("checkout", "--", "src", "include")
        assert path.read_text() == before and fp.verify()[0]


def test_an_editors_save_while_the_best_attempt_is_really_built_is_kept(linked, monkeypatch):
    net, slug, _, fp, path, name, code = linked
    before, theirs = path.read_text(), path.read_text() + "\n/* typed in an editor */\n"
    try:
        with net.store.tx() as db:
            db.execute("UPDATE functions SET status='open', best_source=? WHERE name=?",
                       (code.replace("{", "{ /* tidier */", 1), name))
        saved = _saves_during(monkeypatch, net.forks, "_build_unit", path, theirs)
        assert "error" not in net.forks.function_diff(slug, name, "best")  # built in the copy: their file isn't touched
        assert saved and path.read_text() == theirs
    finally:
        monkeypatch.undo()
        with net.store.tx() as db:
            db.execute("UPDATE functions SET status='matched' WHERE name=?", (name,))
        path.write_text(before)
        assert fp.verify()[0]


@pytest.fixture(scope="module")
def two_sections(gc, tmp_path_factory):
    """The demo with game.c's code in a code section of its own before .text, as one GameCube game has (#377: dtk
    calls both .text, so the import renames the first .text1)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("demo_gc_build", DEMO / "build.py")
    demo_build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo_build)
    work = tmp_path_factory.mktemp("two")
    build = work / "build"
    shutil.copytree(DOL.parent, build)
    mw = toolchains.require("mwcc") / "GC" / "1.3.2"
    wibo = [str(toolchains.binary("wibo"))] if sys.platform != "win32" else []

    def run(*argv):
        subprocess.run([str(a) for a in argv], cwd=build, check=True, capture_output=True)
    run(*wibo, mw / "mwcceppc.exe", *demo_build.CFLAGS, "-pragma", 'section code_type ".text1"', "-i", "src/game", "-c",
        "src/game/game.c", "-o", "game.o")
    lcf = build / "demo.lcf"
    lcf.write_text(lcf.read_text().replace(".text ALIGN(0x20):{}", ".text1 ALIGN(0x20):{}\n        .text ALIGN(0x20):{}"))
    run(*wibo, mw / "mwldeppc.exe", "-fp", "hardware", "-nodefaults", "-lcf", "demo.lcf", "-o", "two.elf",
        *(f"{name}.o" for name in ("crt0", "ppcrt", "main", "libc", "game", *demo_build.ZLIB_UNITS)))
    run(toolchains.binary("dtk"), "elf2dol", "two.elf", "main.dol")
    net = RomNetwork(work / "app.db", work)
    slug = net.import_rom(build / "main.dol", confirmed=True, log=lambda *_: None)
    with open(build / "two.elf", "rb") as f:
        return net, slug, {s.name: s["st_value"] for s in ELFFile(f).get_section_by_name(".symtab").iter_symbols()
                           if s["st_info"]["type"] == "STT_FUNC"}


def test_code_in_a_second_code_section_matches_and_links_where_it_was(two_sections):
    """#377: a match in either section is still one after the whole project is measured, and a finished file is
    linked at its own address. Then the project as a decompdecomp before made it: its matches in .text1 were
    reopened by every measure, and on_start brings them back."""
    net, slug, syms = two_sections
    fp = net.forks.get(slug)[1]
    version = fp.manifest["version"]
    agent, _ = net.local_agent("gc-sections")
    libc = ROOT / "projects" / "demo-rom" / "src" / "libc.c"
    names = {}
    for source, name in ((GAME, "clamp_s32"), (GAME, "checksum_save"), (libc, "memset")):
        names[name] = f"fn_{syms[name]:08X}"
        code = csource.get(source.read_text(), name).replace(name + "(", names[name] + "(", 1).replace("size_t", "u32")
        res = net.attempt(agent, names[name], code, slug)
        assert res["matched"], res["text"]

    def statuses():
        return {name: net._function(auto, slug)["status"] for name, auto in names.items()}
    net.forks.check(slug, log=lambda *_: None, build=True)
    assert set(statuses().values()) == {"matched"}, statuses()

    at = syms["checksum_save"]
    for start in (min(a for a in syms.values() if a > at), at):  # (what follows it first: then it's alone in its file)
        old = net.forks.file_status(slug, f"fn_{start:08X}").splitlines()[0][3:]
        assert net.forks.split_file(agent, slug, old, f"0x{start:X}").startswith("✅")
    net.forks.link(slug, log=lambda *_: None)
    assert fp.unit(net._function(names["checksum_save"], slug)["unit"]).complete and fp.verify()[0]
    with open(fp.root / "build" / version / "main.elf", "rb") as f:
        elf = ELFFile(f)
        sym = elf.get_section_by_name(".symtab").get_symbol_by_name(names["checksum_save"])[0]
        assert (sym["st_value"], elf.get_section(sym["st_shndx"]).name) == (at, ".text1")

    from decompnet.consoles.gc_wii.scratch import CODE_SECTIONS

    conf = fp.root / "configure.py"
    text = conf.read_text()
    assert CODE_SECTIONS.strip() in text
    conf.write_text(text.replace(CODE_SECTIONS.rstrip("\n"), "").replace("Object(Matching", "Object(NonMatching"))
    assert fp.git("commit", "-qam", "as made before")[0]
    fp.update_manifest(analysis=1)
    net.forks.check(slug, log=lambda *_: None, build=True)
    assert statuses() == {"clamp_s32": "open", "checksum_save": "open", "memset": "matched"}
    net.console(net.project_row(slug)).on_start(net, slug, log=lambda *_: None)
    assert set(statuses().values()) == {"matched"} and fp.manifest["analysis"] == 2
    assert CODE_SECTIONS.strip() in conf.read_text() and fp.verify()[0]
