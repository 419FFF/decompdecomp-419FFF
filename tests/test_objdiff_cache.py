"""A diff is kept until one of the files it came from changes, and each caller gets its own copy."""
from decompnet.forks import objdiff


def test_diff_is_kept_until_a_file_changes(tmp_path, monkeypatch):
    calls = []

    def fake(target, base, symbol, cwd, options, project, unit):
        calls.append(symbol)
        return objdiff.FunctionDiff(symbol, 50.0, [], 4, {}, [], {}, [], [], [])

    monkeypatch.setattr(objdiff, "_diff", fake)
    target, base = tmp_path / "t.o", tmp_path / "b.o"
    target.write_bytes(b"target")
    base.write_bytes(b"base")
    first = objdiff.diff(target, base, "f", tmp_path)
    first.rows = ["changed by the caller"]
    again = objdiff.diff(target, base, "f", tmp_path)
    assert calls == ["f"] and again.rows == []
    base.write_bytes(b"rebuilt base")
    objdiff.diff(target, base, "f", tmp_path)
    objdiff.diff(target, base, "g", tmp_path)
    assert calls == ["f", "f", "g"]


def test_the_diffs_of_one_unit_hold_its_functions_once(tmp_path, monkeypatch):
    def fake(target, base, symbol, cwd, options, project, unit):
        size = target.stat().st_size  # (another build of the target: other functions)
        return objdiff.FunctionDiff(symbol, 50.0, [], 4, {}, ["f", "g"], {"f": ["l" + "wz"] * size, "g": ["b" + "lr"]}, [], [], [])

    monkeypatch.setattr(objdiff, "_diff", fake)
    target, base = tmp_path / "t.o", tmp_path / "b.o"
    target.write_bytes(b"target")
    base.write_bytes(b"base")
    f, g = (objdiff.diff(target, base, name, tmp_path) for name in "fg")
    assert f.ops is g.ops and f.order is g.order and f.ops == {"f": ["lwz"] * 6, "g": ["blr"]}
    target.write_bytes(b"another target")
    other = objdiff.diff(target, base, "f", tmp_path)
    assert len(other.ops["f"]) == 14 and len(f.ops["f"]) == 6
