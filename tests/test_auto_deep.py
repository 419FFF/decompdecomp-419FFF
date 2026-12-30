"""The automatic deep permuter searches what agents give back, but leaves a project's last functions to its agents."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from decompnet.app import auto_deep, deep_permuter
from decompnet.app.agents import SCHEMA
from decompnet.app.engine import RomNetwork


@pytest.fixture
def app(tmp_path, monkeypatch):
    net = RomNetwork(tmp_path / "app.db", tmp_path)
    with net.store.tx() as db:
        for sql in SCHEMA:
            db.execute(sql)
        net.pid = db.execute("INSERT INTO projects(slug,name,root,config) VALUES('game','Game',?,?)",
                             (str(tmp_path), json.dumps({"kind": "rom"}))).lastrowid
    began, letgo = [], threading.Event()

    def run(net, slug, name, minutes, variants, log, **_):
        began.append(name)
        while not letgo.wait(0.01):
            log.check_cancel()
        return {"reason": "done", "tested": 1, "matched": False}
    monkeypatch.setattr(deep_permuter, "run", run)
    deep = auto_deep.AutoDeep(net, SimpleNamespace(data={"auto_deep_permute": True, "deep_autopilot_parallel": 2}))
    deep.last = 0
    yield net, deep, began
    letgo.set()
    deep.pool.shutdown(wait=True)


def functions(net, n):
    with net.store.tx() as db:
        for i in range(n):
            db.execute("INSERT INTO functions(project_id,name,n_insns,status,best_source,best_score) "
                       "VALUES(?,?,10,'open','int f;',40)", (net.pid, f"f{i}"))


def helper(net, state="working", **options):
    with net.store.tx() as db:
        db.execute("DELETE FROM helpers")
        db.execute("INSERT INTO helpers(project,kind,name,label,options,state) VALUES('game','claude','a','A',?,?)",
                   (json.dumps(options), state))


def until(what):
    end = time.time() + 5
    while not what() and time.time() < end:
        time.sleep(0.01)
    assert what()


def test_the_last_functions_are_the_agents_until_they_stop(app):
    net, deep, began = app
    functions(net, 5)
    helper(net)
    deep.waiting.add((net.pid, "f0"))
    deep.step()
    assert not deep.running and deep.waiting == {(net.pid, "f0")}
    helper(net, "stopped")
    deep.step()
    until(lambda: began == ["f0"])


@pytest.mark.parametrize("n,state,options", [(40, "working", {}), (5, "working", {"task": "readable"})])
def test_it_searches_where_plenty_is_left_or_agents_only_polish(app, n, state, options):
    net, deep, began = app
    functions(net, n)
    helper(net, state, **options)
    deep.waiting.add((net.pid, "f0"))
    deep.step()
    until(lambda: began == ["f0"])


def test_a_search_lets_go_when_an_agent_starts_and_is_searched_later(app):
    net, deep, began = app
    functions(net, 5)
    deep.waiting.add((net.pid, "f0"))
    deep.step()
    until(lambda: began == ["f0"])
    helper(net)
    deep.step()
    until(lambda: all(run.done() for run in deep.running.values()))
    assert deep.waiting == {(net.pid, "f0")} and not deep.searched
