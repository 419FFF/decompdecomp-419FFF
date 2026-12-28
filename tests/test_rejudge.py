"""Past attempts judged again when what judges them changed (app/rejudge.py). The compiling is left out: the judge
here says which C is right, so these run without any console's compiler."""

import json
import time
from types import SimpleNamespace

import pytest

from decompnet.app import rejudge
from decompnet.app.engine import RomNetwork

RIGHT, WRONG = "int f(void) { return 1; }", "int f(void) { return 2; }"


@pytest.fixture
def game(tmp_path, monkeypatch):
    """A game with one open function: its right C was tried once and judged wrong, its best attempt is another."""
    net = RomNetwork(tmp_path / "decomp.db", tmp_path)
    agent, _ = net.local_agent("claude-opus-5.5-1")
    machine, _ = net.local_agent("autopilot")
    cfg = {"compiler": {"toolchain": "old", "flags": []}}
    with net.store.tx() as db:
        pid = db.execute("INSERT INTO projects(slug,name,description,arch,big_endian,root,config) VALUES(?,?,?,?,?,?,?)",
                         ("game", "Game", "", "mips", 0, str(tmp_path), json.dumps(cfg))).lastrowid
        fid = db.execute("INSERT INTO functions(project_id,name,size,n_insns,target,relocs,asm,seed,unit,vram,rom_offset) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (pid, "f", 8, 2, b"\0" * 8, "[]", "", "", "u", 0, 0)).lastrowid

    def tried(source, score, by=agent, ago=60):
        with net.store.tx() as db:
            db.execute("INSERT INTO attempts(function_id,agent_id,score,source,created_at) VALUES(?,?,?,?,?)",
                       (fid, by.id, score, source, time.time() - ago))

    tried(WRONG, 5)
    tried(RIGHT, 40)
    judged = []

    def judge(proj, fn, toolchain, flags, source):
        judged.append((toolchain, source))
        return source == RIGHT, None, ""

    def attempt(by, name, source, project, **_):
        with net.store.tx() as db:
            db.execute("UPDATE functions SET status='matched', matched_source=? WHERE id=?", (source, fid))
            db.execute("INSERT INTO claims(function_id,agent_id,claimed_at,expires_at) VALUES(?,?,?,?)",
                       (fid, by.id, time.time(), time.time() + 1800))
        return {"matched": True}

    monkeypatch.setattr(net, "_judge_with", judge)
    monkeypatch.setattr(net, "attempt", attempt)
    settings = SimpleNamespace(data={})
    return SimpleNamespace(
        net=net, agent=agent, machine=machine, fid=fid, judged=judged, tried=tried, settings=settings,
        path=tmp_path / "rejudged.json", job=rejudge.Rejudge(net, settings, tmp_path / "rejudged.json"),
        proj=lambda: net.project_row("game"),
        fn=lambda: net.store.one("SELECT * FROM functions WHERE id=?", fid))


def test_a_past_attempt_that_matches_now_is_recorded_and_leaves_no_claim(game):
    assert game.job.step(game.proj()) == 1
    assert game.fn()["status"] == "matched" and game.fn()["matched_source"] == RIGHT
    assert [s for _, s in game.judged] == [WRONG, RIGHT]  # the best first, and not only the best
    assert game.net.store.one("SELECT COUNT(*) AS n FROM claims")["n"] == 0


def test_attempts_are_judged_once_for_each_change_also_after_a_restart(game, monkeypatch):
    monkeypatch.setattr(game.net, "_judge_with", lambda *a: game.judged.append(a[2]) or (False, None, ""))
    assert game.job.step(game.proj()) == 0 and game.judged == ["old", "old"]
    again = rejudge.Rejudge(game.net, game.settings, game.path)
    assert again.step(game.proj()) == 0 and len(game.judged) == 2
    with game.net.store.tx() as db:  # another compiler
        db.execute("UPDATE projects SET config=?", (json.dumps({"compiler": {"toolchain": "new", "flags": []}}),))
    again.step(game.proj())
    assert game.judged[2:] == ["new", "new"]
    monkeypatch.setattr(rejudge, "RULES", rejudge.RULES + 1)  # decompdecomp's own rules
    again.step(game.proj())
    assert len(game.judged) == 6


def test_machine_drafts_and_what_was_tried_since_are_left_out(game):
    with game.net.store.tx() as db:
        db.execute("DELETE FROM attempts")
    game.tried(RIGHT, 40, by=game.machine)
    game.tried(WRONG, 5)
    game.tried("int f(void) { return 3; }", 9, ago=-60)
    assert game.job.step(game.proj()) == 0 and [s for _, s in game.judged] == [WRONG]


def test_a_claimed_function_or_one_whose_file_does_not_build_waits(game, monkeypatch):
    monkeypatch.setattr(rejudge._Rom, "builds", lambda self, fn: False)
    assert game.job.step(game.proj()) == 0 and not game.judged
    monkeypatch.setattr(rejudge._Rom, "builds", lambda self, fn: True)
    with game.net.store.tx() as db:
        db.execute("INSERT INTO claims(function_id,agent_id,claimed_at,expires_at) VALUES(?,?,?,?)",
                   (game.fid, game.agent.id, time.time(), time.time() + 60))
    assert game.job.step(game.proj()) == 0 and not game.judged
    with game.net.store.tx() as db:
        db.execute("DELETE FROM claims")
    assert game.job.step(game.proj()) == 1


def test_it_can_be_turned_off(game):
    game.settings.data["auto_rejudge"] = False
    assert not game.job.on() and game.job.step(game.proj()) == 0 and not game.judged
