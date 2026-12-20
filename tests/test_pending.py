"""A draft in a source file comes out when the app quits, and nothing is kept or written after that."""

import pytest

from decompnet.app import pending


@pytest.fixture(autouse=True)
def open_again(monkeypatch):
    monkeypatch.setattr(pending, "_closing", False)
    monkeypatch.setattr(pending, "_open", set())


def test_quitting_takes_the_drafts_out(tmp_path):
    source = tmp_path / "a.c"
    source.write_text("good\n", encoding="utf-8")
    kept = tmp_path / "b.c"
    kept.write_text("old\n", encoding="utf-8")
    with pending.guard(tmp_path) as matched:
        matched.write(tmp_path, kept, "new\n", lambda: kept.write_text("new\n", encoding="utf-8"))
        matched.keep()
    with pytest.raises(pending.Closing), pending.guard(tmp_path) as draft:
        draft.write(tmp_path, source, "half done\n", lambda: source.write_text("half done\n", encoding="utf-8"))
        assert pending.restore_all() == 1
        assert source.read_text(encoding="utf-8") == "good\n"
        draft.keep()  # judged a match after the quit began: it isn't in the file, so it mustn't be recorded
    assert source.read_text(encoding="utf-8") == "good\n"
    assert kept.read_text(encoding="utf-8") == "new\n"
    assert not list((tmp_path / pending.STATE / "pending").glob("*.json"))
    with pytest.raises(pending.Closing), pending.guard(tmp_path) as late:
        late.write(tmp_path, source, "late\n", lambda: source.write_text("late\n", encoding="utf-8"))
    assert source.read_text(encoding="utf-8") == "good\n"


def test_a_forced_close_is_repaired_at_the_next_start(tmp_path, monkeypatch):
    monkeypatch.setattr(pending, "_recovered", set())
    source = tmp_path / "a.c"
    source.write_text("good\n", encoding="utf-8")
    draft = pending.Draft(tmp_path)  # never finished: the process was killed
    draft.write(tmp_path, source, "half done\n", lambda: source.write_text("half done\n", encoding="utf-8"))
    pending.recover(tmp_path)
    assert source.read_text(encoding="utf-8") == "good\n"
