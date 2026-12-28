"""Which compiler a GameCube game's function is judged with, in a project that has ProDG beside its own (app/prodg.py)."""

from contextlib import nullcontext
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from decompnet.app import prodg
from decompnet.app.forkengine import ForkEngine
from decompnet.forks.project import ForkError

LEAF, GCC = ["lwz", "blr"], ["stwu", "mflr", "stw", "bl", "blr"]
SDK, FRAME = ["mflr", "stw", "stwu", "bl", "blr"], ["stwu", "stw", "blr"]


def test_the_start_of_a_function_tells_who_built_it():
    assert [prodg.tells(ops) for ops in (GCC, SDK, LEAF, FRAME, [])] == ["prodg", "library", None, None, None]


KEPT = ["stwu", "mflr", "stw", "stw", "mr", "bl"]


@pytest.mark.parametrize("ends, by", [
    (["lwz", "mtlr", "lwz", "addi", "blr"], "prodg"), (["lwz", "mtlr", "lmw", "addi", "blr"], "prodg"),
    (["lwz", "lwz", "mtlr", "addi", "blr"], "own"),  # CodeWarrior from 1.3 on: what it saved, then the link register
    (["li", "lwz", "mtlr", "addi", "blr"], None)])
def test_the_end_tells_a_newer_codewarrior_from_gcc(ends, by):
    """Both move the stack pointer first. A game's functions of CodeWarrior 1.3 counted as ProDG's, and were never
    compiled with the project's own compiler, which matched ten of them as they were."""
    assert prodg.tells(KEPT + ends) == by
    assert prodg.tells(["stwu", "mflr", "stw", "bl", "lwz", "mtlr", "addi", "blr"]) is None  # (it saved nothing else)


def test_the_projects_own_area_is_left_to_its_build(monkeypatch, tmp_path):
    own = KEPT + ["lwz", "lwz", "mtlr", "addi", "blr"]
    d = SimpleNamespace(order=["a", "leaf", "b", "between", "sdk"], ops={"a": own, "leaf": LEAF, "b": own, "between": LEAF, "sdk": SDK})
    monkeypatch.setattr(prodg, "settings", lambda root: {"compiler": "p", "library": "l"})
    fp = SimpleNamespace(root=tmp_path, diff=lambda unit, name: d)
    assert [prodg.makers(fp, SimpleNamespace(name="own"), n) for n in ("a", "leaf", "between", "sdk")] == [
        ((), False), ((), False), (("library",), False), (("library",), True)]
    # compiled alone, where the project says with what
    monkeypatch.setattr(prodg, "settings", lambda root: {"library": "l", "own": "o"})
    assert [prodg.makers(fp, SimpleNamespace(name="own"), n) for n in ("a", "leaf", "between", "sdk")] == [
        (("own",), True), (("own",), True), (("own", "library"), False), (("library",), True)]


def test_one_that_doesnt_tell_is_from_who_built_its_neighbours():
    code = {"a": LEAF, "b": GCC, "c": LEAF, "d": GCC, "e": FRAME, "f": SDK, "g": LEAF, "h": SDK, "i": LEAF}
    assert prodg.areas(list(code), code) == {
        "a": ("prodg",), "b": ("prodg",), "c": ("prodg",), "d": ("prodg",), "e": ("prodg", "library"),
        "f": ("library",), "g": ("library",), "h": ("library",), "i": ("library",)}
    assert prodg.areas(["a"], {"a": LEAF}) == {"a": ()}


@pytest.mark.parametrize("has, symbol, wanted", [
    ({"compiler": "p", "library": "l"}, "sdk", (("library",), True)),
    ({"compiler": "p", "library": "l"}, "leaf", (("prodg", "library"), False)),
    ({"compiler": "p"}, "sdk", ((), False)),  # not set up: the project's own
    ({"compiler": "p"}, "leaf", (("prodg",), False)),
])
def test_only_the_compilers_the_project_has_judge(monkeypatch, tmp_path, has, symbol, wanted):
    d = SimpleNamespace(order=["gcc", "leaf", "sdk"], ops={"gcc": GCC, "leaf": LEAF, "sdk": SDK})
    monkeypatch.setattr(prodg, "settings", lambda root: has)
    fp = SimpleNamespace(root=tmp_path, diff=lambda unit, name: d)
    assert prodg.makers(fp, SimpleNamespace(name="u"), symbol) == wanted


def test_the_library_compiler_gets_the_projects_flags(monkeypatch, tmp_path):
    ran = []

    def run(command, **kwargs):
        ran.append(command)
        (tmp_path / "build" / "library" / "f.o").write_bytes(b"object")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(prodg.subprocess, "run", run)
    made, log = prodg.build(tmp_path, {"library": "old/mwcceppc.exe", "library_flags": ["-O4,p"]}, "f", "int f;", "library")
    assert made == tmp_path / "build" / "library" / "f.o" and not log
    assert ran[0][:3] == ["old/mwcceppc.exe", "-O4,p", "-c"] and len(ran) == 1
    (tmp_path / "src" / "library").mkdir(parents=True)
    (tmp_path / "src" / "library" / "f.c").write_text("")
    assert prodg.kept(tmp_path, "f") and not prodg.kept(tmp_path, "g")


def _engine(monkeypatch, tmp_path, prodg_score, own_score, makers=(("prodg",), False)):
    """A project with a leaf function open; what each compiler's try scores, and which tries were made."""
    tries = []
    fp = SimpleNamespace(root=tmp_path, unit=lambda name: SimpleNamespace(name="u", source="u.c"), manifest={})
    engine = ForkEngine.__new__(ForkEngine)
    engine.work = lambda slug: ({"id": 1}, fp, {"platform": "gc"})
    engine._fn = lambda slug, name: {"name": "f", "status": "open", "unit": "u", "meta": "{}"}
    engine._meta = lambda fn: {"symbol": "f"}
    engine._names = lambda meta, fn: ["f"]
    engine._find = lambda source, names: ("f", (0, len(source)))
    monkeypatch.setattr(prodg, "settings", lambda root: {})
    monkeypatch.setattr(prodg, "makers", lambda *a: makers)

    def with_prodg(forks, agent, proj, fp, fn, unit, symbol, source, quiet, below=None, by="prodg"):
        tries.append((by, source))
        return {"by": by, "matched": prodg_score == 0, "score": prodg_score} if below is None or prodg_score < below else None

    monkeypatch.setattr(prodg, "attempt", with_prodg)
    real = ForkEngine._attempt

    def attempt(self, *args, own=False, **kwargs):
        if own:
            tries.append(("own", args[3]))
            return {"by": "own", "matched": own_score == 0, "score": own_score}
        return real(self, *args, own=own, **kwargs)

    monkeypatch.setattr(ForkEngine, "_attempt", attempt)
    return engine, tries


@pytest.mark.parametrize("prodg_score, own_score, by, made", [
    (0, 50, "prodg", ["prodg"]),
    (40, 0, "own", ["prodg", "library", "own"]),
    (40, 50, "prodg", ["prodg", "library", "own", "prodg", "library"]),
    (60, 50, "own", ["prodg", "library", "own", "prodg", "library"]),
])
def test_one_between_two_compilers_functions_gets_the_best_of_them_all(monkeypatch, tmp_path, prodg_score, own_score, by, made):
    engine, tries = _engine(monkeypatch, tmp_path, prodg_score, own_score, makers=(("prodg", "library"), False))
    got = engine._attempt(None, "game", "f", "int f(void) { return 1; }", True, "extern int D;")
    assert got["by"] == by and [t[0] for t in tries] == made
    assert tries[0][1].startswith("extern int D;")


def test_one_of_a_single_compilers_is_judged_with_that_alone(monkeypatch, tmp_path):
    engine, tries = _engine(monkeypatch, tmp_path, 40, 0, makers=(("library",), True))
    got = engine._attempt(None, "game", "f", "int f(void) { return 1; }")
    assert got["by"] == "library" and [t[0] for t in tries] == ["library"]


def test_a_tidier_version_goes_to_the_compiler_that_matched_it(monkeypatch, tmp_path):
    """A matched function that doesn't show who built it went to the project's own compiler, which refused it."""
    engine, tries = _engine(monkeypatch, tmp_path, 0, 50, makers=(("library", "prodg"), False))
    engine._fn = lambda slug, name: {"name": "f", "status": "matched", "unit": "u", "meta": "{}"}
    (tmp_path / "src" / "prodg").mkdir(parents=True)
    (tmp_path / "src" / "prodg" / "f.c").write_text("int f;")
    assert engine._attempt(SimpleNamespace(id=1, name="a"), "p", "f", "int f;")["by"] == "prodg"
    assert [by for by, _ in tries] == ["prodg"]


@pytest.mark.parametrize("refused", [False, True])
def test_a_match_is_saved_before_it_is_recorded(monkeypatch, tmp_path, refused):
    """A save the project refuses (an editor changed the file meanwhile) must not leave a match without its file."""
    done = []

    def commit(proj, fp, paths, message):
        done.append((paths, (tmp_path / paths[0]).read_text()))
        if refused:
            raise ForkError("changed meanwhile")

    net = SimpleNamespace(keep_diff=lambda *a: None, _record=lambda *a, **k: done.append(k["matched"]))
    forks = SimpleNamespace(net=net, _build_locks={1: nullcontext()}, _commit_paths=commit)
    fp = SimpleNamespace(root=tmp_path, diff=lambda *a: SimpleNamespace(match_percent=100.0, literals=[], matched=True, rows=[]))
    monkeypatch.setattr(prodg, "build", lambda *a: (tmp_path / "f.o", ""))
    monkeypatch.setattr(prodg.onefunction, "target", lambda *a: tmp_path / "t.o")
    fn = {"id": 1, "name": "f", "n_insns": 3, "status": "open"}
    with pytest.raises(ForkError) if refused else nullcontext():
        prodg.attempt(forks, SimpleNamespace(id=1, name="a"), {"id": 1}, fp, fn, _Unit("t.o", "b.o"), "f", "int f;", None)
    saved = (["src/prodg/f.c"], '#include "common.h"\n\nint f;\n')
    assert done == ([saved] if refused else [saved, True])


@dataclass
class _Unit:
    target: str
    base: str
    mappings: dict | None = None


@pytest.mark.parametrize("made, said, unsaid", [
    ((("prodg",), True), ["its compiler: ProDG", "GCC 2.95", "every declaration"], "isn't certain"),
    ((("own",), True), ["its compiler: the project's CodeWarrior, by itself", "every declaration"], "GCC"),
    ((("prodg", "library"), False), ["isn't certain", "tries ProDG, the SDK libraries' older CodeWarrior and"], "which compile_and_diff"),
    (((), False), ["the project's own CodeWarrior, in the source file's build"], "every declaration")])
def test_the_brief_names_the_compiler_before_the_first_try(monkeypatch, tmp_path, made, said, unsaid):
    monkeypatch.setattr(prodg, "settings", lambda root: {})
    monkeypatch.setattr(prodg, "makers", lambda *a: made)
    line, = prodg.brief(SimpleNamespace(root=tmp_path), None, "f")
    assert all(part in line for part in said) and unsaid not in line
    monkeypatch.setattr(prodg, "settings", lambda root: None)
    assert prodg.brief(SimpleNamespace(root=tmp_path), None, "f") == []  # (a project of one compiler)


def test_a_machine_draft_is_told_what_is_outside_the_small_data_areas(tmp_path):
    (tmp_path / "config" / "G").mkdir(parents=True)
    (tmp_path / "config" / "G" / "symbols.txt").write_text(
        "f = .text:0x80003300; // type:function\nfar = .bss:0x80200000; // type:object size:0x4\n"
        "table = .data:0x80100000; // type:object\nnear = .sbss:0x80260000; // type:object size:0x4\n")
    far = prodg.far_data(tmp_path)
    assert far == {"far", "table"}
    draft = ("s32 f(void) {\n    extern s32 far;\n    extern s32 near;\n    extern u8 *table;\n"
             "    g(&far, table);\n    near = far;\n    return far.unk4;\n}\n")
    assert prodg.tell(draft, "f", far) == (
        "s32 f(void) {\n    extern s32 far[];\n    extern s32 near;\n    extern u8 *table[];\n"
        "    g(far, table[0]);\n    near = far[0];\n    return far[0].unk4;\n}\n")


def test_arguments_a_function_never_reads_keep_their_registers():
    assert prodg.tell("void f(void *arg2) {\n}\n", "f", ()) == "void f(s32 arg0, s32 arg1, void *arg2) {\n}\n"
    for kept in ("void f(void *arg0, s32 arg2) {\n}\n", "void f(void) {\n    g(arg1);\n}\n"):
        assert prodg.tell(kept, "f", ()) == kept


def test_a_draft_that_would_not_compile_is_loosened():
    draft = ("s32 f(void *arg0) {\n    void g(s32, s32);\n    void h(s32);\n    void k(s32);\n"
             "    g(1);\n    k(2);\n    if (h(3) != 0) {\n        *(arg0 + 4) = 1;\n    }\n"
             "    *(s16 *)(arg0 + 8) = sp10;\n    return *(void *)0xCC006000;\n}\n")
    assert prodg.loosen(draft, "f") == (
        "#pragma mpwc_relax on\ns32 f(s8 *arg0) {\n    s32 sp10;\n    void g();\n    s32 h(s32);\n    void k(s32);\n"
        "    g(1);\n    k(2);\n    if (h(3) != 0) {\n        *(s32 *)(arg0 + 4) = 1;\n    }\n"
        "    *(s16 *)(arg0 + 8) = sp10;\n    return *(s32 *)0xCC006000;\n}\n")
    assert prodg.loosen("s32 other;\n", "f") == "s32 other;\n"


@pytest.mark.parametrize("alone", [True, False])
def test_a_draft_compiled_by_itself_brings_what_its_file_declares(monkeypatch, tmp_path, alone):
    (tmp_path / "a.c").write_text("extern s32 count;\n")
    if alone:
        (tmp_path / "prodg.json").write_text("{}")
    text = "extern s32 count;\n\nvoid f(void) {\n    count = 1;\n}\n"
    monkeypatch.setattr("decompnet.app.forkengine.drafts.draft", lambda *a, **k: text)
    monkeypatch.setattr("decompnet.app.forkengine.transfer.drafts", lambda *a: [])
    monkeypatch.setattr("decompnet.app.forkengine.transfer.lookalikes", lambda *a: [])
    engine = SimpleNamespace(_meta=lambda fn: {}, _names=lambda meta, fn: ["f"],
                             _find=lambda code, names: ("f", (code.index("void f"), len(code))))
    fp = SimpleNamespace(root=tmp_path, needs=lambda version: {})
    unit = SimpleNamespace(scratch=None, name="a", source="a.c")
    made = [code for _, code in ForkEngine._autopilot_drafts(engine, None, fp, {"platform": "gc"}, {"name": "f"}, unit)]
    assert made and all(("extern s32 count;" in code) is alone for code in made)
