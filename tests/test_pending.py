"""A draft in a source file comes out when the app quits, and nothing is kept or written after that."""

from types import SimpleNamespace

import pytest

from decompnet import consoles
from decompnet.app import pending


@pytest.fixture(autouse=True)
def open_again(monkeypatch):
    monkeypatch.setattr(pending, "_closing", False)
    monkeypatch.setattr(pending, "_open", set())
    monkeypatch.setattr(pending, "_trials", set())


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


class Settings:
    """A console whose per-file settings are two dicts, as a project's JSON maps are."""

    def __init__(self):
        self.compiler, self.flags = {"a.c": "own"}, {"a.c": ["/GS"]}

    def file_compiler(self, fp, source):
        return self.compiler[source]

    def file_flags(self, fp, source):
        return self.flags[source]

    def set_file_compiler(self, fp, source, compiler):
        self.compiler[source] = compiler

    def set_file_flags(self, fp, source, flags):
        self.flags[source] = flags


def trying(tmp_path, console):
    fp = SimpleNamespace(root=tmp_path)
    trial = pending.Trial(fp, console, "xbox", "a.c", "own", ["/GS"])
    trial.change(console.set_file_compiler, fp, "a.c", "other")
    trial.change(console.set_file_flags, fp, "a.c", [])
    return fp, trial


def test_quitting_puts_a_tried_compiler_back(tmp_path):
    console = Settings()
    fp, trial = trying(tmp_path, console)
    assert pending.restore_all() == 1
    assert (console.compiler["a.c"], console.flags["a.c"]) == ("own", ["/GS"])
    with pytest.raises(pending.Closing):
        trial.keep()  # it matched after the quit began: it isn't set any more, so it mustn't be committed
    with pytest.raises(pending.Closing):
        trial.change(console.set_file_compiler, fp, "a.c", "next")
    assert not list((tmp_path / pending.STATE / "pending-settings").glob("*.json"))


def test_a_killed_trial_is_undone_at_the_next_start(tmp_path, monkeypatch):
    monkeypatch.setattr(pending, "_recovered", set())
    console = Settings()
    monkeypatch.setattr(consoles, "get", lambda platform: console)
    trying(tmp_path, console)  # never closed: the process was killed
    pending.recover(tmp_path)
    assert (console.compiler["a.c"], console.flags["a.c"]) == ("own", ["/GS"])
    assert not list((tmp_path / pending.STATE / "pending-settings").glob("*.json"))


def test_what_is_kept_stays_and_what_is_not_comes_back(tmp_path):
    console = Settings()
    fp, trial = trying(tmp_path, console)
    trial.keep()
    trial.close()
    assert console.compiler["a.c"] == "other"
    fp, trial = trying(tmp_path, console)
    trial.close()
    assert console.compiler["a.c"] == "own"
    assert pending.restore_all() == 0
