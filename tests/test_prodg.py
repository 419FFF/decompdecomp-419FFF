"""Which compiler a GameCube game's function is judged with, in a project that has ProDG beside its own (app/prodg.py)."""

from types import SimpleNamespace

import pytest

from decompnet.app import prodg
from decompnet.app.forkengine import ForkEngine

LEAF = ["lwz r3, 0x4(r3)", "blr"]
GCC = ["stwu r1, -0x10(r1)", "mflr r0", "stw r0, 0x14(r1)", "blr"]
SDK = ["mflr r0", "stw r0, 0x4(r1)", "stwu r1, -0x8(r1)", "blr"]


@pytest.mark.parametrize("asm, needs, either", [(LEAF, False, True), (GCC, True, False), (SDK, False, False)])
def test_the_stack_frame_tells_the_compiler_and_none_tells_nothing(asm, needs, either, tmp_path):
    fp = SimpleNamespace(root=tmp_path, diff=lambda unit, symbol: SimpleNamespace(target_asm=lambda: "\n".join(asm)))
    assert (prodg.needs(fp, None, "f"), prodg.either(fp, None, "f")) == (needs, either)
    assert prodg.wants(asm) == needs


def _engine(monkeypatch, tmp_path, prodg_score, own_score):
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
    monkeypatch.setattr(prodg, "needs", lambda *a: False)
    monkeypatch.setattr(prodg, "either", lambda *a: True)

    def with_prodg(forks, agent, proj, fp, fn, unit, symbol, source, quiet, below=None):
        tries.append(("prodg", source))
        return {"by": "prodg", "matched": prodg_score == 0, "score": prodg_score} if prodg_score < below else None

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
    (40, 0, "own", ["prodg", "own"]),
    (40, 50, "prodg", ["prodg", "own", "prodg"]),
    (60, 50, "own", ["prodg", "own", "prodg"]),
])
def test_a_function_without_a_frame_gets_the_better_of_both_compilers(monkeypatch, tmp_path, prodg_score, own_score, by, made):
    engine, tries = _engine(monkeypatch, tmp_path, prodg_score, own_score)
    got = engine._attempt(None, "game", "f", "int f(void) { return 1; }", True, "extern int D;")
    assert got["by"] == by and [t[0] for t in tries] == made
    assert tries[0][1].startswith("extern int D;")
