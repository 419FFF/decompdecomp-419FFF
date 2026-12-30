"""Sidebar visibility for projects undergoing initial import, fork clone, save restore, or room join."""

from __future__ import annotations

import threading
import time

import pytest
from starlette.testclient import TestClient

from decompnet.app import collab, saves, window
from decompnet.app.engine import RomNetwork
from decompnet.app.server import build

from .test_loading import tiny_game

PORT, SECRET = 6498, "import-sidebar-secret"
WINDOW = {"User-Agent": f"Mozilla/5.0 AppleWebKit/605.1.15 {window.TOKEN_AGENT}{SECRET}"}
WRITE = {"X-Decomp": "1"}


@pytest.fixture
def server(tmp_path):
    home = tmp_path / "home"
    (home / ".decomp").mkdir(parents=True)
    net = RomNetwork(home / ".decomp" / "decomp.db", home)
    mcp, manager, security, _ = build(net, home / ".decomp", PORT, SECRET)
    app = mcp.streamable_http_app(transport_security=security, host="127.0.0.1")
    client = TestClient(app, base_url=f"http://127.0.0.1:{PORT}", headers=WINDOW)
    yield client, net, home
    manager.shutdown()


def wait_job(client: TestClient, jid: str) -> dict:
    for _ in range(200):
        data = client.get("/api/job", params={"id": jid}).json()
        if data["state"] != "running":
            return data
        time.sleep(0.01)
    raise AssertionError(f"job {jid} did not finish")


def test_running_import_shows_in_projects_and_state_and_updates_signature(server, monkeypatch):
    """A running import is exposed in /api/projects?since= and /api/state with live step updates that invalidate the
    5-second poll signature, while /api/projects without `since` stays a bare list for backward compatibility."""
    client, net, _ = server
    logged_first = threading.Event()
    allow_second = threading.Event()
    logged_second = threading.Event()
    allow_finish = threading.Event()

    def fake_import(game, **kwargs):
        log = kwargs["log"]
        log("reading header")
        logged_first.set()
        assert allow_second.wait(5)
        log("  splitting   functions\twith   extra\nwhitespace  ")
        logged_second.set()
        assert allow_finish.wait(5)
        tiny_game(net, "sample-game")
        return "sample-game"

    monkeypatch.setattr(net, "import_rom", fake_import)
    monkeypatch.setattr(net, "start_autopilot", lambda slug: None)

    try:
        res = client.post("/api/import?confirmed=1&name=sample.z64&title=Sample+Game&platform_short=N64",
                          content=b"fake-rom-bytes", headers=WRITE)
        assert res.status_code == 200, res.text
        jid = res.json()["job"]
        assert logged_first.wait(5)

        # /api/projects without `since` stays a plain JSON array.
        bare = client.get("/api/projects").json()
        assert isinstance(bare, list) and bare == []

        # /api/state exposes running imports immediately on initial load.
        st = client.get("/api/state").json()
        assert len(st["importing"]) == 1
        entry = st["importing"][0]
        assert entry["id"] == jid
        assert entry["kind"] == "import"
        assert entry["title"] == "Sample Game"
        assert entry["platform_short"] == "N64"
        assert entry["state"] == "running"
        assert entry["step"] == "reading header"
        assert entry["error"] is None
        assert isinstance(entry["started"], (int, float))

        # /api/projects?since= includes `importing` and honors `same` until something changes.
        first = client.get("/api/projects?since=").json()
        assert first["projects"] == []
        assert first["importing"] == [entry]
        assert client.get(f"/api/projects?since={first['sig']}").json() == {"sig": first["sig"], "same": True}

        # A new log line updates `step` (whitespace-collapsed) and changes `sig`.
        allow_second.set()
        assert logged_second.wait(5)
        second = client.get(f"/api/projects?since={first['sig']}").json()
        assert "same" not in second
        assert second["sig"] != first["sig"]
        assert second["importing"][0]["step"] == "splitting functions with extra whitespace"
        assert len(second["importing"][0]["step"]) <= 120
    finally:
        allow_second.set()
        allow_finish.set()

    done = wait_job(client, jid)
    assert done["state"] == "done" and done["result"] == {"slug": "sample-game"}

    # Once done, the job drops out of `importing` and the created project appears in `projects`.
    after = client.get(f"/api/projects?since={second['sig']}").json()
    assert after["importing"] == []
    assert [p["slug"] for p in after["projects"]] == ["sample-game"]
    assert client.get("/api/state").json()["importing"] == []


def test_all_project_creating_job_kinds_report_metadata_newest_first(server, tmp_path, monkeypatch):
    """Demo imports, upload/path fallbacks, fork clones, save restores and room joins all appear in `importing`
    newest-first with clean titles and platform labels, while unrelated background jobs stay out."""
    client, net, _ = server
    release = threading.Event()
    started = [threading.Event() for _ in range(5)]
    idx = {"n": 0}

    def hold(log, slug: str):
        i = idx["n"]
        idx["n"] += 1
        started[i].set()
        assert release.wait(5)
        return slug

    monkeypatch.setattr(net, "import_rom", lambda game, **kw: hold(kw["log"], "imp-slug"))
    monkeypatch.setattr(net, "start_autopilot", lambda slug: None)
    monkeypatch.setattr(net.forks, "clone", lambda repo, **kw: hold(kw["log"], "fork-slug"))
    monkeypatch.setattr(saves, "restore", lambda net_, source, game, log=None: {"slug": hold(log, "restore-slug")})
    monkeypatch.setattr(collab, "join_room", lambda net_, link, name, game, log=None: hold(log, "join-slug"))

    game_file = tmp_path / "own-copy.z64"
    game_file.write_bytes(b"game-bytes")

    try:
        j_demo = client.post("/api/import?demo=1", content=b"", headers=WRITE).json()["job"]
        assert started[0].wait(5)
        time.sleep(0.01)

        j_upload = client.post("/api/import?confirmed=1&name=archive-game.iso",
                               content=b"iso", headers=WRITE).json()["job"]
        assert started[1].wait(5)
        time.sleep(0.01)

        j_fork = client.post("/api/fork", json={"repo": "https://github.com/owner/sample-decomp.git",
                                                "platform": "gc"}, headers=WRITE).json()["job"]
        assert started[2].wait(5)
        time.sleep(0.01)

        j_restore = client.post("/api/restore", json={"source": "/saves/my-rpg/progress",
                                                      "path": str(game_file), "confirmed": True},
                                headers=WRITE).json()["job"]
        assert started[3].wait(5)
        time.sleep(0.01)

        j_join = client.post(
            f"/api/collab/join?link=https://room.test/join/CODE1&name=alex&confirmed=1&path={game_file}",
            content=b"", headers=WRITE,
        ).json()["job"]
        assert started[4].wait(5)

        importing = client.get("/api/projects?since=").json()["importing"]
        assert [item["id"] for item in importing] == [j_join, j_restore, j_fork, j_upload, j_demo]
        by_id = {item["id"]: item for item in importing}
        assert (by_id[j_demo]["kind"], by_id[j_demo]["title"], by_id[j_demo]["platform_short"]) == ("import", "Demo Quest 64", "N64")
        assert (by_id[j_upload]["kind"], by_id[j_upload]["title"], by_id[j_upload]["platform_short"]) == ("import", "archive-game", "")
        assert (by_id[j_fork]["kind"], by_id[j_fork]["title"], by_id[j_fork]["platform_short"]) == ("fork", "sample-decomp", "GameCube")
        assert (by_id[j_restore]["kind"], by_id[j_restore]["title"]) == ("restore", "my-rpg")
        assert (by_id[j_join]["kind"], by_id[j_join]["title"]) == ("join", "Team room")
        assert all(item["step"] == "starting" for item in importing)
    finally:
        release.set()

    for jid in (j_demo, j_upload, j_fork, j_restore, j_join):
        wait_job(client, jid)
    assert client.get("/api/projects?since=").json()["importing"] == []


def test_cancelled_import_leaves_importing_list(server, monkeypatch):
    """Cancelling a running import removes it from `importing` once the worker stops."""
    client, net, _ = server
    entered = threading.Event()
    proceed = threading.Event()

    def slow_import(game, **kw):
        entered.set()
        proceed.wait(5)
        kw["log"].check_cancel()
        return "never"

    monkeypatch.setattr(net, "import_rom", slow_import)

    try:
        jid = client.post("/api/import?confirmed=1&name=slow.bin&title=Slow+Game",
                          content=b"data", headers=WRITE).json()["job"]
        assert entered.wait(5)
        assert [i["id"] for i in client.get("/api/projects?since=").json()["importing"]] == [jid]
        # Dismissing a running job is refused.
        assert client.post("/api/job/dismiss", json={"id": jid}, headers=WRITE).json() == {"dismissed": False}
        assert client.post("/api/job/cancel", json={"id": jid}, headers=WRITE).json() == {"cancelled": True}
    finally:
        proceed.set()

    done = wait_job(client, jid)
    assert done["state"] == "cancelled"
    assert client.get("/api/projects?since=").json()["importing"] == []
    assert client.get("/api/state").json()["importing"] == []


def test_failed_import_stays_in_importing_until_dismissed(server, monkeypatch):
    """A failed import stays visible in `importing` with its error until POST /api/job/dismiss clears it."""
    client, net, _ = server

    def broken_import(game, **kw):
        kw["log"]("inspecting header")
        raise ValueError("corrupt game header")

    monkeypatch.setattr(net, "import_rom", broken_import)

    jid = client.post("/api/import?confirmed=1&name=bad.z64&title=Broken+Game&platform_short=N64",
                      content=b"bad", headers=WRITE).json()["job"]
    failed = wait_job(client, jid)
    assert failed["state"] == "error" and failed["error"] == "corrupt game header"

    before = client.get("/api/projects?since=").json()
    assert len(before["importing"]) == 1
    item = before["importing"][0]
    assert item["id"] == jid
    assert item["state"] == "error"
    assert item["error"] == "corrupt game header"
    assert item["step"] == "corrupt game header"
    assert client.get("/api/state").json()["importing"] == [item]

    # Write guard applies to /api/job/dismiss too.
    assert client.post("/api/job/dismiss", json={"id": jid}).status_code == 403
    assert client.post("/api/job/dismiss", json={"id": "missing"}, headers=WRITE).json() == {"dismissed": False}
    assert client.post("/api/job/dismiss", json={"id": jid}, headers=WRITE).json() == {"dismissed": True}

    after = client.get(f"/api/projects?since={before['sig']}").json()
    assert "same" not in after
    assert after["sig"] != before["sig"]
    assert after["importing"] == []
    assert client.get("/api/state").json()["importing"] == []
