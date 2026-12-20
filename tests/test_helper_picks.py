"""One helper's own order, functions sent to it, and helpers that only take what they're sent. A hand-made project:
nothing to build, so these run without a compiler."""
import json

import pytest

from decompnet.app import agents
from decompnet.app.engine import RomNetwork

SLUG = "hand"
SIZES = {"small": 4, "middle": 40, "big": 400}


@pytest.fixture
def made(tmp_path, monkeypatch):
    net = RomNetwork(tmp_path / "decomp.db", tmp_path)
    # (the briefing reads a compiler and the program, which this project has none of)
    monkeypatch.setattr(net, "_brief", lambda fn, agent, header="": f"{header} {fn['name']}")
    with net.store.tx() as db:
        pid = db.execute("INSERT INTO projects(slug,name,root,config) VALUES(?,?,?,?)",
                         (SLUG, SLUG, str(tmp_path), json.dumps({"kind": "rom"}))).lastrowid
        for name, n in SIZES.items():
            db.execute("INSERT INTO functions(project_id,name,size,n_insns,asm,status,unit,meta) "
                       "VALUES(?,?,?,?,'','open','text','{}')", (pid, name, n * 4, n))
    manager = agents.Manager(net, tmp_path, "http://127.0.0.1:1/mcp")

    def helper(name):
        s = manager._record(SLUG, "claude", name, name, {})
        s.state = "working"
        return s, net.local_agent(name)[0]

    return net, manager, helper


def release(net):
    with net.store.tx() as db:
        db.execute("DELETE FROM claims")


def test_one_helpers_order_wins_over_the_projects(made):
    net, manager, helper = made
    s, agent = helper("picked")
    _, other = helper("follows")
    net.set_claim_order(SLUG, "easiest")
    manager.set_order(s.id, "hardest")
    assert s.snapshot()["claim_order"] == "hardest"
    assert net.claim_row(agent, SLUG)["name"] == "big"
    assert net.claim_row(other, SLUG)["name"] == "small"
    manager.set_order(s.id, "")
    release(net)
    assert net.claim_row(agent, SLUG)["name"] == "small"  # follows the project again
    with pytest.raises(ValueError):
        manager.set_order(s.id, "sideways")


def test_a_function_sent_to_a_helper_is_its_next(made):
    net, manager, helper = made
    s, agent = helper("picked")
    _, other = helper("follows")
    net.set_claim_order(SLUG, "hardest")
    assert "takes it next" in manager.send(s.id, "big")
    assert net.claim_row(other, SLUG)["name"] != "big"  # kept for the one it was sent to
    assert net.claim_row(agent, SLUG)["name"] == "big" and s.snapshot()["sent"] == []
    third, _ = helper("third")
    with pytest.raises(ValueError, match="working on"):
        manager.send(third.id, "big")
    manager.send(s.id, "small")
    manager.send(s.id, "small", remove=True)
    assert s.snapshot()["sent"] == []


def test_a_helper_that_waits_takes_only_what_it_is_sent(made):
    net, manager, helper = made
    s, agent = helper("waits")
    manager.set_order(s.id, agents.ONLY_SENT)
    assert not manager._has_work(s, agent.id)
    assert net.claim_row(agent, SLUG) is None
    with pytest.raises(Exception, match="only the functions they send"):
        net.claim_row(agent, SLUG, "small")
    manager.send(s.id, "small")
    assert manager._has_work(s, agent.id)
    assert "small" in net.claim_many(agent, SLUG, 6)
    assert net.store.one("SELECT COUNT(*) AS n FROM claims WHERE agent_id=?", agent.id)["n"] == 1


def test_a_long_function_comes_in_parts():
    from decompnet.app import tools
    text = "\n".join(f"{i:05d} mov eax, ecx" for i in range(5000))
    n = len(tools._parts(text))
    assert n > 2
    got = [tools.paged(text, "big", i).split("\n\n--- ")[0] for i in range(1, n + 1)]
    assert "\n".join(got) == text and all(len(g) <= tools.PART_CHARS + 100 for g in got)  # nothing lost
    assert 'part=2' in tools.paged(text, "big") and "the last" in tools.paged(text, "big", n)
    assert tools.paged("short", "small") == "short"
    with pytest.raises(Exception, match="isn't one"):
        tools.paged(text, "big", n + 1)


def test_an_agent_keeps_its_function_and_takes_the_one_it_needs(made):
    net, _, helper = made
    _, agent = helper("needs")
    held = net.claim_row(agent, SLUG, "big")["name"]
    assert "You hold big and small" in net.claim_needed(agent, SLUG, held, "small")
    assert net.store.one("SELECT COUNT(*) AS n FROM claims WHERE agent_id=?", agent.id)["n"] == 2
    assert net.claim_row(agent, SLUG, "small")["name"] == "small"  # the second compiles like the first
    assert net.claim_row(agent, SLUG, "big")["name"] == "big"
    with pytest.raises(Exception, match="more than one"):
        net.claim_needed(agent, SLUG, held, "middle")


def test_new_matches_are_tried_on_the_other_platform_once(made, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from decompnet.app import auto_transfer, transfer
    net, _, _ = made
    with net.store.tx() as db:  # two platforms of one game
        db.execute("UPDATE projects SET config=? WHERE slug=?", (json.dumps({"kind": "rom", "platform": "ps2"}), SLUG))
        db.execute("INSERT INTO projects(slug,name,root,config) VALUES('other','other',?,?)",
                   (str(tmp_path), json.dumps({"kind": "rom", "platform": "gc"})))
    fid = net.store.one("SELECT id FROM functions WHERE name='small'")["id"]
    monkeypatch.setattr(transfer, "candidates", lambda n, p: [{"id": fid}] if p["slug"] == SLUG else [])
    monkeypatch.setattr(transfer, "drafts", lambda e, p, f: [("extern int x;", "int small(void) { return x; }")])
    sent = []
    monkeypatch.setattr(net, "attempt", lambda agent, name, source, project=None: sent.append(source) or
                        {"matched": False})
    worker = auto_transfer.AutoTransfer(net, SimpleNamespace(data={}), tmp_path / "tried.json")
    worker.step()
    assert sent == ["extern int x;\nint small(void) { return x; }"]
    worker.swept = None  # something new matched: the same draft isn't tried again, nor after a restart
    worker.step()
    auto_transfer.AutoTransfer(net, SimpleNamespace(data={}), tmp_path / "tried.json").step()
    assert len(sent) == 1


def test_linked_projects_lookup_wrong_pairs_and_the_paired_order(made, tmp_path, monkeypatch):
    from decompnet.app import crossref, tools
    net, _, helper = made
    with net.store.tx() as db:
        db.execute("UPDATE projects SET config=? WHERE slug=?", (json.dumps({"kind": "rom", "platform": "ps2"}), SLUG))
        other = db.execute("INSERT INTO projects(slug,name,root,config) VALUES('other','other',?,?)",
                           (str(tmp_path), json.dumps({"kind": "rom", "platform": "gc"}))).lastrowid
        db.execute("INSERT INTO functions(project_id,name,size,n_insns,asm,status,unit,meta,matched_source) "
                   "VALUES(?,'theirs',16,4,'','matched','text','{}','int theirs(void) { return 1; }')", (other,))
    proj = net._project(SLUG)
    monkeypatch.setattr(crossref, "references", lambda n, p: crossref._marked(n, p, {"big": [(other, "theirs", True)]}))
    net.paired_matched = lambda slug: crossref.matched_names(net, net._project(slug))
    _, agent = helper("pairs")
    assert net.claim_row(agent, SLUG, strategy="paired")["name"] == "big"  # not the smallest: the one with a match
    said = crossref.describe(net, proj, net._function("big", SLUG))
    assert "theirs in project other (matched" in said and "return 1" in said
    crossref.mark(net, proj, net._function("big", SLUG), "other", "theirs", False, "pairs")
    assert "No counterpart" in crossref.describe(net, proj, net._function("big", SLUG))
    assert crossref.matched_names(net, proj) == []
    assert {"counterpart", "mark_pair"} <= set(tools.tool_names(False)) and "paired" in tools.CLAIM_ORDERS


def test_paired_order_gives_only_pairs_until_none_are_left(made):
    net, _, helper = made
    _, agent = helper("pairs")
    net.paired_matched = lambda slug: ["middle", "big"]
    net.set_claim_order(SLUG, "paired")
    assert "small" not in net.claim_many(agent, SLUG, 6)  # no unpaired neighbour either
    got = [net.claim_row(agent, SLUG)["name"]]
    release(net)
    with net.store.tx() as db:
        db.execute("UPDATE functions SET status='matched' WHERE name IN ('middle','big')")
    assert got[0] in ("middle", "big")
    assert net.claim_row(agent, SLUG)["name"] == "small"  # none left: the usual queue


def test_code_order_and_linked_search(made, tmp_path, monkeypatch):
    from decompnet.app import crossref
    net, _, _ = made
    one = {f"a{i}": (10, set(), [], [], {}, 100 + i) for i in range(4)}
    two = {f"b{i}": (12, set(), [], [], {}, 900 + i) for i in range(4)}
    assert crossref._by_order({"a0": "b0", "a3": "b3"}, one, two) == {f"a{i}": f"b{i}" for i in range(4)}
    with net.store.tx() as db:
        db.execute("UPDATE projects SET config=? WHERE slug=?", (json.dumps({"kind": "rom", "platform": "ps2"}), SLUG))
        other = db.execute("INSERT INTO projects(slug,name,root,config) VALUES('other','other',?,?)",
                           (str(tmp_path), json.dumps({"kind": "rom", "platform": "gc"}))).lastrowid
        db.execute("INSERT INTO functions(project_id,name,size,n_insns,asm,status,unit,meta,matched_source) "
                   "VALUES(?,'theirs',16,4,'','matched','text','{}','void theirs(int *p) { OpenDoor(p); }')", (other,))
    proj = net._project(SLUG)
    found = {"theirs": (4, {"s:door.wav"}, [], [], {"o:92": 1}, 5)}
    monkeypatch.setattr(crossref, "references", lambda n, p: {"big": [(other, "theirs", True)]})
    monkeypatch.setitem(crossref._cache, (id(net), proj["id"]), {"functions": {other: found}})
    for query in ("opendoor", "door.wav 0x5c", "big"):
        said = crossref.search(net, proj, query)
        assert "theirs in other (matched), paired with your big" in said, query
    assert "Nothing in other" in crossref.search(net, proj, "window")


def test_a_rom_try_gives_its_claim_back(made, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from decompnet.app import auto_transfer, transfer
    net, _, _ = made
    fids = [r["id"] for r in net.store.all("SELECT id FROM functions ORDER BY id")]
    monkeypatch.setattr(transfer, "drafts", lambda e, p, f: [("", f"int f{f['id']}(void) {{ return 0; }}")])

    def attempt(agent, name, source, project=None):  # as the ROM judge: one claim an agent, kept after a miss
        with net.store.tx() as db:
            assert not db.execute("SELECT 1 FROM claims WHERE agent_id=?", (agent.id,)).fetchone()
            db.execute("INSERT INTO claims SELECT id, ?, 0, 9e12 FROM functions WHERE name=?", (agent.id, name))
        return {"matched": False}

    monkeypatch.setattr(net, "attempt", attempt)
    worker = auto_transfer.AutoTransfer(net, SimpleNamespace(data={}), tmp_path / "tried.json")
    proj = net._project(SLUG)
    assert [worker.try_one(proj, fid) for fid in fids] == ["far"] * len(fids)
    assert not net.store.all("SELECT 1 FROM claims")


def test_best_odds_and_hardest_orders(made):
    net, _, helper = made
    _, agent = helper("odds")
    with net.store.tx() as db:  # the small one was given up on: (4 insns, 3 give-ups) is worse odds than 40 fresh
        db.execute("UPDATE functions SET abandons=3 WHERE name='small'")
    for order, first in (("odds", "middle"), ("tough", "small")):
        net.set_claim_order(SLUG, order)
        release(net)
        assert net.claim_row(agent, SLUG)["name"] == first, order


def test_most_beneficial_takes_the_largest_reasonable_fresh_one(made):
    net, _, helper = made
    _, agent = helper("gain")
    net.set_claim_order(SLUG, "beneficial")
    assert net.claim_row(agent, SLUG)["name"] == "big"  # 400 instructions: still within reach
    release(net)
    with net.store.tx() as db:
        db.execute("UPDATE functions SET n_insns=401 WHERE name='big'")  # past it: after the rest
    assert net.claim_row(agent, SLUG)["name"] == "middle"
    release(net)
    with net.store.tx() as db:
        db.execute("UPDATE functions SET abandons=1 WHERE name='middle'")  # fresh before larger
    assert net.claim_row(agent, SLUG)["name"] == "small"


def test_the_slow_look_is_kept_and_looked_at_again_on_a_change():
    import threading
    import time

    from decompnet.app.cached import Cached
    looks, go = [], threading.Event()
    go.set()

    def look():
        go.wait(5)
        looks.append(1)
        return len(looks)

    kept = Cached(look, fresh=0.05)
    assert kept.get("a") == 1 and kept.get("a") == 1
    assert kept.get("b") == 2  # something changed: looked at before answering
    time.sleep(0.1)
    go.clear()  # the look behind takes its time
    assert kept.get("b") == 2  # old: the last answer now
    go.set()
    for _ in range(200):
        if kept.value == 3:
            break
        time.sleep(0.01)
    assert kept.value == 3
