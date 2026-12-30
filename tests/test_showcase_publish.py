"""Phase 2 showcase publishing, aggregate progress/summary.json, git remote detection, and routes.

All tests run strictly offline using local temporary projects and stubbed HTTP calls.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import threading
import time
import urllib.error
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from decompnet import __version__
from decompnet.app import engine, save_readme, saves, server, site_config, window
from decompnet.network import NetworkError


@pytest.fixture(autouse=True)
def isolated_showcase(tmp_path, monkeypatch):
    monkeypatch.setenv("DECOMP_SITE_CONFIG", "on")
    monkeypatch.setenv("DECOMP_UPDATES", "on")
    monkeypatch.delenv("DECOMP_SITE_CONFIG_URL", raising=False)
    monkeypatch.delenv("DECOMP_SITE_PROJECTS_URL", raising=False)
    monkeypatch.setattr(site_config, "cache_file", lambda: tmp_path / "site_config.json")
    site_config.reset_cache()
    yield
    site_config.reset_cache()


def _seed_rom_project(tmp_path: Path, slug: str = "sample-rom", **cfg_extra) -> tuple[engine.RomNetwork, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    net = engine.RomNetwork(tmp_path / "app.db", tmp_path / "workspace")
    root = tmp_path / "workspace" / slug
    root.mkdir(parents=True, exist_ok=True)
    cfg = {
        "kind": "rom",
        "platform": "n64",
        "rom": {"sha1": "a" * 40, "file": "sample.z64", "title": "Sample ROM"},
        "compiler": {"toolchain": "gcc-2.7.2-kmc", "flags": ["-O2"]},
        **cfg_extra,
    }
    with net.store.tx() as db:
        pid = db.execute(
            "INSERT INTO projects(slug, name, arch, root, config) VALUES(?, 'Sample ROM', 'mips', ?, ?)",
            (slug, str(root), json.dumps(cfg)),
        ).lastrowid
        db.execute(
            "INSERT INTO context_versions(project_id, version, header, created_at, unit) VALUES(?, 1, '/* h */\n', 0, '')",
            (pid,),
        )
        claude_id = db.execute(
            "INSERT INTO agents(name, owner, token_hash) VALUES('claude-opus-1', 'local', 'tok-1')"
        ).lastrowid
        codex_id = db.execute(
            "INSERT INTO agents(name, owner, token_hash) VALUES('codex-mini-1', 'local', 'tok-2')"
        ).lastrowid
        rows = [
            ("secret_matched_fn", 0x80000000, 100, 25, "matched", "int secret_matched_fn(void) { return 42; }\n", claude_id, None, None, 1, "{}"),
            ("second_matched_fn", 0x80000100, 200, 50, "matched", "int second_matched_fn(void) { return 7; }\n", codex_id, None, None, 0, "{}"),
            ("attempted_fn", 0x80000200, 100, 25, "open", None, None, "int attempted_fn(void) { return 0; }\n", 150, 0, "{}"),
            ("untried_fn", 0x80000300, 100, 25, "open", None, None, None, None, 0, "{}"),
            ("handwritten_asm_fn", 0x80000400, 64, 16, "asm", None, None, None, None, 0, "{}"),
            ("library_fn", 0x80000500, 48, 12, "matched", "void library_fn(void) {}\n", claude_id, None, None, 0, '{"set_aside":"library"}'),
            ("removed_fn", 0x80000600, 32, 8, "open", None, None, None, None, 0, '{"gone":true}'),
        ]
        for name, vram, size, insns, status, msrc, magent, bsrc, bscore, readable, meta in rows:
            db.execute(
                "INSERT INTO functions(project_id, name, vram, size, n_insns, status, matched_source, matched_agent_id, "
                "best_source, best_score, readable, unit, meta) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)",
                (pid, name, vram, size, insns, status, msrc, magent, bsrc, bscore, readable, meta),
            )
    return net, root


def _seed_fork_project(tmp_path: Path, slug: str = "sample-fork", **cfg_extra) -> tuple[engine.RomNetwork, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    net = engine.RomNetwork(tmp_path / "app.db", tmp_path / "workspace")
    root = tmp_path / "workspace" / slug
    root.mkdir(parents=True, exist_ok=True)
    (root / "objdiff.json").write_text('{"units": []}', encoding="utf-8")
    cfg = {
        "kind": "fork",
        "platform": "nds",
        "ready": True,
        "compiler": "mwccarm-2.0",
        "rebuild_verified": True,
        **cfg_extra,
    }
    net.forks._register(slug, "Sample Project", "fork", root, cfg, "x")
    agent, _ = net.local_agent("claude-sonnet-1")
    with net.store.tx() as db:
        db.execute(
            "INSERT INTO functions(project_id, name, size, n_insns, status, unit, matched_source, matched_agent_id, readable, meta) "
            "VALUES(1, 'private_sym_alpha', 60, 15, 'matched', 'u1', 'void private_sym_alpha(void) {}', ?, 1, '{}')",
            (agent.id,),
        )
        db.execute(
            "INSERT INTO functions(project_id, name, size, n_insns, status, unit, best_source, best_score, best_agent_id, meta) "
            "VALUES(1, 'private_sym_beta', 40, 10, 'open', 'u1', 'int private_sym_beta(void) { return 1; }', 20, ?, ?)",
            (agent.id, json.dumps({"source": "src/u1.c"})),
        )
        db.execute(
            "INSERT INTO functions(project_id, name, size, n_insns, status, unit, meta) "
            "VALUES(1, 'asm_stub', 16, 4, 'asm', 'u1', '{}')"
        )
    return net, root


def test_summary_json_written_on_rom_and_project_saves_with_no_leaks_and_stable_timestamp(tmp_path):
    # 1. ROM mode save
    rom_net, rom_root = _seed_rom_project(tmp_path / "rom", rebuild_verified=True)
    saves.save(rom_net, "sample-rom")
    summary_file = rom_root / "progress" / save_readme.SUMMARY
    assert summary_file.is_file()
    raw = summary_file.read_text(encoding="utf-8")
    assert len(raw.encode("utf-8")) < 1024
    # Must contain zero symbol names, source code, or local filesystem paths.
    for forbidden in ("secret_matched_fn", "second_matched_fn", "return 42", str(tmp_path), "sample.z64"):
        assert forbidden not in raw

    data = json.loads(raw)
    assert data["schema_version"] == 1
    assert data["kind"] == "rom_save"
    assert data["platform"] == "n64"
    assert data["compiler"] == "gcc-2.7.2-kmc"
    assert data["matched_functions"] == 2
    assert data["total_functions"] == 4
    assert data["set_aside_functions"] == 2
    assert data["polished_functions"] == 1
    assert data["matched_bytes"] == 300
    assert data["total_code_bytes"] == 500
    assert data["match_percent"] == 50.0
    assert data["byte_percent"] == 60.0
    assert data["rebuild_verified"] is True
    assert data["saved_at"].endswith("Z") and "T" in data["saved_at"]

    # Unchanged re-save must NOT rewrite saved_at (avoids noisy git diffs).
    pinned = {**data, "saved_at": "2025-01-01T00:00:00Z"}
    summary_file.write_text(json.dumps(pinned, indent=2) + "\n", encoding="utf-8")
    saves.save(rom_net, "sample-rom")
    assert json.loads(summary_file.read_text(encoding="utf-8"))["saved_at"] == "2025-01-01T00:00:00Z"

    # Changing a function updates both stats and saved_at.
    with rom_net.store.tx() as db:
        db.execute("UPDATE functions SET readable=1 WHERE name='second_matched_fn'")
    saves.save(rom_net, "sample-rom")
    updated = json.loads(summary_file.read_text(encoding="utf-8"))
    assert updated["polished_functions"] == 2
    assert updated["saved_at"] != "2025-01-01T00:00:00Z"

    # 2. Project-mode save
    fork_net, fork_root = _seed_fork_project(tmp_path / "fork")
    saves.save(fork_net, "sample-fork")
    fork_summary_file = fork_root / "progress" / save_readme.SUMMARY
    assert fork_summary_file.is_file()
    fork_raw = fork_summary_file.read_text(encoding="utf-8")
    assert len(fork_raw.encode("utf-8")) < 1024
    for forbidden in ("private_sym_alpha", "private_sym_beta", "return 1", str(tmp_path)):
        assert forbidden not in fork_raw
    fork_data = json.loads(fork_raw)
    assert fork_data["schema_version"] == 1
    assert fork_data["kind"] == "project"
    assert fork_data["platform"] == "nds"
    assert fork_data["compiler"] == "mwccarm-2.0"
    assert fork_data["matched_functions"] == 1
    assert fork_data["total_functions"] == 2
    assert fork_data["set_aside_functions"] == 1
    assert fork_data["polished_functions"] == 1
    assert fork_data["matched_bytes"] == 60
    assert fork_data["total_code_bytes"] == 100
    assert fork_data["match_percent"] == 50.0
    assert fork_data["byte_percent"] == 60.0
    assert fork_data["rebuild_verified"] is True


def test_summary_json_is_ignored_by_progress_sync_and_rejects_directory(tmp_path):
    net, root = _seed_rom_project(tmp_path / "sync-test")
    saves.save(net, "sample-rom")
    net.progress.sync("sample-rom", force=True)
    folder = root / "progress"
    summary_file = folder / save_readme.SUMMARY
    assert summary_file.is_file()

    # Progress sync ignores summary.json cleanly even if edited externally (not treated as manifest/conflict/source).
    summary_file.write_text("<<<<<<< HEAD\n{\"external\": true}\n>>>>>>> branch\n", encoding="utf-8")
    assert net.progress.sync("sample-rom", force=True) is False
    assert save_readme.SUMMARY not in net.progress._baseline(1).disk.files

    # A directory at summary.json is refused by both save and progress sync when publishing a change.
    summary_file.unlink()
    summary_file.mkdir()
    with pytest.raises(NetworkError, match="wrong type"):
        saves.save(net, "sample-rom")
    with net.store.tx() as db:
        db.execute("UPDATE functions SET best_source='int untried_fn(void) { return 0; }\n', best_score=10 "
                   "WHERE name='untried_fn'")
    with pytest.raises(NetworkError, match="wrong type"):
        net.progress.sync("sample-rom", force=True)


def test_summary_json_rejects_symlink_before_writing(tmp_path):
    net, root = _seed_rom_project(tmp_path / "symlink-test")
    saves.save(net, "sample-rom")
    net.progress.sync("sample-rom", force=True)
    summary_file = root / "progress" / save_readme.SUMMARY
    summary_file.unlink()
    outside = tmp_path / "outside-summary.json"
    outside.write_text("untouched", encoding="utf-8")
    try:
        summary_file.symlink_to(outside)
    except OSError as error:
        pytest.skip(f"symlinks are unavailable: {error}")
    with pytest.raises(NetworkError, match="symbolic links"):
        saves.save(net, "sample-rom")
    with net.store.tx() as db:
        db.execute("UPDATE functions SET best_source='int untried_fn(void) { return 0; }\n', best_score=10 "
                   "WHERE name='untried_fn'")
    with pytest.raises(NetworkError, match="symbolic links"):
        net.progress.sync("sample-rom", force=True)
    assert outside.read_text(encoding="utf-8") == "untouched"


@pytest.mark.parametrize("raw, expected", [
    ("git@github.com:org/repo.git", "https://github.com/org/repo"),
    ("git@github.com:org/repo", "https://github.com/org/repo"),
    ("ssh://git@github.com/org/repo.git", "https://github.com/org/repo"),
    ("https://github.com/org/repo.git", "https://github.com/org/repo"),
    ("https://github.com/org/repo/", "https://github.com/org/repo"),
    ("git@gitlab.com:group/sub/repo.git", "https://gitlab.com/group/sub/repo"),
    ("https://codeberg.org/team/game-decomp.git", "https://codeberg.org/team/game-decomp"),
    ("http://github.com/org/repo.git", None),
    ("https://user:secret@github.com/org/repo.git", None),
    ("https://ghp_secretToken@github.com/org/repo.git", None),
    ("ssh://user:pass@github.com/org/repo.git", None),
    ("/home/user/projects/repo", None),
    (r"C:\Users\me\repo", None),
    ("file:///tmp/repo", None),
    ("git@internal.corp:team/repo.git", None),
    ("https://github.com/org/repo?token=123", None),
    ("https://github.com/org/../evil", None),
])
def test_normalize_and_detect_git_remote(tmp_path, monkeypatch, raw, expected):
    assert saves._normalize_git_remote(raw) == expected

    # Exercise detect_git_remote through stubbed subprocess.run.
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    monkeypatch.setattr(saves.shutil, "which", lambda name: "git")
    monkeypatch.setattr(
        saves.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, stdout=raw + "\n", stderr=""),
    )
    assert saves.detect_git_remote(repo_dir) == expected


def test_detect_git_remote_with_real_git_and_project_repo_url_precedence(tmp_path):
    if not shutil.which("git"):
        pytest.skip("needs git")
    net, root = _seed_rom_project(tmp_path / "rom-git")
    progress_dir = root / "progress"
    progress_dir.mkdir(parents=True)
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "remote", "add", "origin", "git@github.com:team/root-repo.git"],
                   check=True, capture_output=True)
    proj = net.store.one("SELECT * FROM projects WHERE slug='sample-rom'")
    assert saves.project_repo_url(net, proj) == "https://github.com/team/root-repo"

    # A dedicated progress/ git remote takes precedence over the project root remote.
    subprocess.run(["git", "init", str(progress_dir)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(progress_dir), "remote", "add", "origin", "ssh://git@gitlab.com/team/save-repo.git"],
                   check=True, capture_output=True)
    assert saves.project_repo_url(net, proj) == "https://gitlab.com/team/save-repo"

    # Project mode checks cfg["repo_url"] first before git remote.
    fnet, froot = _seed_fork_project(tmp_path / "fork-git", repo_url="https://github.com/community/sample.git")
    fproj = fnet.store.one("SELECT * FROM projects WHERE slug='sample-fork'")
    assert saves.project_repo_url(fnet, fproj) == "https://github.com/community/sample"


def test_build_tile_map_bounds_size_and_tie_priority():
    assert site_config.build_tile_map([]) == ""
    assert site_config.build_tile_map(["matched", "attempt", "open", "aside"]) == "maos"
    # Tie-breaking priority: m > a > o > s
    assert site_config.build_tile_map(["open", "matched"], max_tiles=1) == "m"
    assert site_config.build_tile_map(["open", "attempt"], max_tiles=1) == "a"
    assert site_config.build_tile_map(["aside", "open"], max_tiles=1) == "o"
    # 5,000 functions compress to <= 1,200 tiles with only [maos] characters.
    large = ["matched", "attempt", "open", "aside"] * 1250
    tiles = site_config.build_tile_map(large)
    assert 0 < len(tiles) <= 1200
    assert set(tiles) <= {"m", "a", "o", "s"}


def test_showcase_submit_url_encodes_safe_params_and_respects_origin(monkeypatch):
    monkeypatch.setenv("DECOMP_SITE_CONFIG_URL", "https://config-only.decompdecomp.xyz:8443/api/app-config")
    assert site_config.site_origin() == "https://config-only.decompdecomp.xyz:8443"

    monkeypatch.setenv("DECOMP_SITE_PROJECTS_URL", "https://staging.decompdecomp.xyz/api/projects")
    assert site_config.site_origin() == "https://staging.decompdecomp.xyz"
    url = site_config.showcase_submit_url({
        "title": "Sample Game",
        "repo": "https://github.com/org/sample-game",
        "platform": "N64",
        "match": 42.5,
        "matched": 17,
        "total": 40,
        "kind": "rom_save",
        "compiler": "gcc-2.7.2-kmc",
    })
    assert url.startswith("https://staging.decompdecomp.xyz/projects?")
    assert url.endswith("#submit")
    assert "title=Sample+Game" in url
    assert "repo=https%3A%2F%2Fgithub.com%2Forg%2Fsample-game" in url
    assert "platform=n64" in url
    assert "match=42.50" in url
    assert "matched=17" in url
    assert "total=40" in url
    assert "kind=rom_save" in url
    assert "compiler=gcc-2.7.2-kmc" in url

    # Unsafe repo URLs and unknown kinds are omitted cleanly.
    unsafe = site_config.showcase_submit_url({
        "title": "Only Title",
        "repo": "http://insecure.example/repo",
        "kind": "evil",
    })
    assert "repo=" not in unsafe and "kind=" not in unsafe
    assert unsafe == "https://staging.decompdecomp.xyz/projects?title=Only+Title#submit"


def test_publish_showcase_allowlists_payload_sends_bearer_and_never_leaks_token(monkeypatch):
    secret_token = "sc_live_SUPER_SECRET_TOKEN_987654"
    captured: dict = {}

    def fake_post(url: str, body: bytes, headers: dict[str, str], timeout: float) -> bytes:
        captured["url"] = url
        captured["body"] = json.loads(body.decode("utf-8"))
        captured["headers"] = headers
        captured["timeout"] = timeout
        return json.dumps({
            "ok": True,
            "slug": "sample-game",
            "match_percent": 50.0,
            "url": "https://decompdecomp.xyz/projects/sample-game",
            "badge_url": "https://decompdecomp.xyz/badge/sample-game.svg",
            "card_url": "https://decompdecomp.xyz/card/sample-game.svg",
        }).encode("utf-8")

    monkeypatch.setattr(site_config, "_post_json_bytes", fake_post)
    result = site_config.publish_showcase("sample-game", secret_token, {
        "schema_version": 999,
        "kind": "rom_save",
        "matched_functions": 10,
        "total_functions": 20,
        "set_aside_functions": 3,
        "polished_functions": 4,
        "matched_bytes": 400,
        "total_code_bytes": 800,
        "match_percent": 50.0,
        "compiler": "gcc-2.7.2-kmc",
        "rebuild_verified": True,
        "tile_map": "mmaaooss",
        "model_stats": {f"model-{i}": i + 1 for i in range(15)} | {"zero": 0, "bool": True},
        # Sensitive / unexpected keys that MUST be stripped:
        "local_path": "/home/user/roms/game.z64",
        "source": "int secret(void) { return 1; }",
        "symbols": ["secret_fn"],
        "token": secret_token,
    })

    assert captured["url"] == "https://decompdecomp.xyz/api/projects/sample-game/publish"
    assert captured["headers"]["Authorization"] == f"Bearer {secret_token}"
    assert captured["headers"]["Content-Type"] == "application/json"
    assert captured["headers"]["User-Agent"] == f"decompdecomp/{__version__} (showcase-publish)"
    sent = captured["body"]
    assert sent["schema_version"] == 1
    assert sent["kind"] == "rom_save"
    assert sent["tile_map"] == "mmaaooss"
    assert len(sent["model_stats"]) == 12
    assert "zero" not in sent["model_stats"] and "bool" not in sent["model_stats"]
    for forbidden in ("local_path", "source", "symbols", "token"):
        assert forbidden not in sent
    assert result == {
        "ok": True,
        "slug": "sample-game",
        "match_percent": 50.0,
        "url": "https://decompdecomp.xyz/projects/sample-game",
        "badge_url": "https://decompdecomp.xyz/badge/sample-game.svg",
        "card_url": "https://decompdecomp.xyz/card/sample-game.svg",
    }

    # Invalid slug and invalid token are rejected cleanly.
    with pytest.raises(NetworkError, match="slug"):
        site_config.publish_showcase("BAD_SLUG!", secret_token, {})
    with pytest.raises(NetworkError, match="token") as exc_tok:
        site_config.publish_showcase("sample-game", "bad token\nwith spaces", {})
    assert "bad token" not in str(exc_tok.value)

    # HTTP error echoing the token must scrub it before raising NetworkError.
    def fake_401(url: str, body: bytes, headers: dict[str, str], timeout: float) -> bytes:
        err_body = json.dumps({"error": f"bad token {secret_token}"}).encode("utf-8")
        raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, io.BytesIO(err_body))

    monkeypatch.setattr(site_config, "_post_json_bytes", fake_401)
    with pytest.raises(NetworkError) as exc_401:
        site_config.publish_showcase("sample-game", secret_token, {})
    assert secret_token not in str(exc_401.value)
    assert "rejected" in str(exc_401.value).lower()

    # Respects DECOMP_SITE_CONFIG=off without making any HTTP call.
    monkeypatch.setenv("DECOMP_SITE_CONFIG", "off")
    called = []
    monkeypatch.setattr(site_config, "_post_json_bytes", lambda *a: called.append(a) or b"{}")
    with pytest.raises(NetworkError, match="DECOMP_SITE_CONFIG=off"):
        site_config.publish_showcase("sample-game", secret_token, {})
    assert called == []


def test_fetch_community_projects_parses_phase2_fields(monkeypatch):
    payload = {
        "schema_version": 1,
        "projects": [
            {
                "slug": "rom-save-demo",
                "title": "ROM Save Demo",
                "kind": "rom_save",
                "platform": "ps2",
                "platform_name": "PlayStation 2",
                "repo_url": "https://github.com/example/rom-save-demo",
                "description": "Community save repo",
                "match_percent": 63.45,
                "matched_functions": 120,
                "total_functions": 189,
                "matched_bytes": 12000,
                "total_bytes": 18900,
                "compiler": "ee-gcc-2.96",
                "rebuild_verified": True,
                "stars": 42,
                "last_commit_at": "2026-12-01T12:00:00Z",
                "url": "https://decompdecomp.xyz/projects/rom-save-demo",
            },
            {
                "slug": "bad slug with spaces",
                "title": "Sanitized Project",
                "kind": "other",
                "platform": "gc",
                "repo_url": "https://github.com/example/sanitized",
                "matched_functions": -5,
                "total_functions": True,
                "stars": -1,
                "url": "javascript:alert(1)",
            },
        ],
    }
    monkeypatch.setattr(site_config, "_fetch_bytes", lambda url: json.dumps(payload).encode("utf-8"))
    items = site_config.fetch_community_projects()
    assert len(items) == 2
    assert items[0] == {
        "slug": "rom-save-demo",
        "title": "ROM Save Demo",
        "kind": "rom_save",
        "platform": "ps2",
        "platform_name": "PlayStation 2",
        "repo_url": "https://github.com/example/rom-save-demo",
        "description": "Community save repo",
        "match_percent": 63.45,
        "matched_functions": 120,
        "total_functions": 189,
        "matched_bytes": 12000,
        "total_bytes": 18900,
        "compiler": "ee-gcc-2.96",
        "rebuild_verified": True,
        "stars": 42,
        "last_commit_at": "2026-12-01T12:00:00Z",
        "url": "https://decompdecomp.xyz/projects/rom-save-demo",
    }
    assert items[1]["slug"] == ""
    assert items[1]["kind"] == "project"
    assert items[1]["matched_functions"] is None
    assert items[1]["total_functions"] is None
    assert items[1]["stars"] is None
    assert items[1]["url"] == ""


def test_showcase_routes_config_publish_and_opt_in_save_hook(tmp_path, monkeypatch):
    net, root = _seed_rom_project(tmp_path / "srv")
    home = tmp_path / "srv" / ".decomp"
    home.mkdir(parents=True, exist_ok=True)
    secret = "test-showcase-secret"
    mcp, manager, security, _quit = server.build(net, home, 6479, secret)
    app = mcp.streamable_http_app(transport_security=security, host="127.0.0.1")
    headers = {"User-Agent": f"{window.TOKEN_AGENT}{secret}", "X-Decomp": "1"}
    publish_token = "sc_tok_abc1234567890"

    try:
        with TestClient(app, base_url="http://127.0.0.1:6479", headers=headers) as client:
            # 404 on unknown project
            assert client.get("/api/showcase/info", params={"slug": "missing"}).status_code == 404

            # Initial info before configuring showcase
            r0 = client.get("/api/showcase/info", params={"slug": "sample-rom"})
            assert r0.status_code == 200
            info0 = r0.json()
            assert info0["enabled"] is True
            assert info0["kind"] == "rom_save"
            assert info0["platform"] == "n64"
            assert info0["compiler"] == "gcc-2.7.2-kmc"
            assert info0["stats"]["matched_functions"] == 2
            assert info0["stats"]["total_functions"] == 4
            assert info0["stats"]["polished_functions"] == 1
            assert info0["showcase_configured"] is False
            assert info0["token_hint"] == ""
            assert "token" not in info0
            assert info0["submit_url"].startswith("https://decompdecomp.xyz/projects?")

            # Configure slug + token + flags; raw token must NEVER come back.
            rc = client.post("/api/showcase/config", json={
                "slug": "sample-rom",
                "showcase_slug": "my-sample-rom",
                "token": publish_token,
                "auto_publish": False,
                "include_models": True,
            })
            assert rc.status_code == 200
            cfg_res = rc.json()
            assert cfg_res["showcase_slug"] == "my-sample-rom"
            assert cfg_res["showcase_configured"] is True
            assert cfg_res["token_hint"] == "sc_tok_a…"
            assert cfg_res["auto_publish"] is False
            assert cfg_res["include_models"] is True
            assert publish_token not in json.dumps(cfg_res)

            # Toggling auto_publish without passing token preserves the stored token.
            rt = client.post("/api/showcase/config", json={
                "slug": "sample-rom",
                "auto_publish": True,
            })
            assert rt.status_code == 200
            tog = rt.json()
            assert tog["showcase_configured"] is True
            assert tog["auto_publish"] is True
            assert tog["token_hint"] == "sc_tok_a…"
            assert publish_token not in json.dumps(tog)

            # Manual publish uses stored token and includes model_stats when include_models=True.
            published_calls: list[tuple[str, str, dict]] = []

            def fake_publish(sc_slug: str, tok: str, snap: dict, timeout: float = 10.0) -> dict:
                published_calls.append((sc_slug, tok, snap))
                return {
                    "ok": True,
                    "slug": sc_slug,
                    "match_percent": snap["match_percent"],
                    "url": f"https://decompdecomp.xyz/projects/{sc_slug}",
                    "badge_url": f"https://decompdecomp.xyz/badge/{sc_slug}.svg",
                    "card_url": f"https://decompdecomp.xyz/card/{sc_slug}.svg",
                }

            monkeypatch.setattr(site_config, "publish_showcase", fake_publish)
            rp = client.post("/api/showcase/publish", json={"slug": "sample-rom"})
            assert rp.status_code == 200, rp.text
            pub_res = rp.json()
            assert pub_res["ok"] is True
            assert pub_res["slug"] == "my-sample-rom"
            assert pub_res["last_published_at"].endswith("Z")
            assert len(published_calls) == 1
            sc_slug, tok, snap = published_calls[0]
            assert sc_slug == "my-sample-rom" and tok == publish_token
            assert snap["model_stats"] == {"claude-opus-1": 1, "codex-mini-1": 1}
            assert set(snap["tile_map"]) <= {"m", "a", "o", "s"}

            # /api/save with auto_publish=True triggers background publish and never leaks token to manifest/summary.
            done_event = threading.Event()

            def bg_publish(sc_slug: str, tok: str, snap: dict, timeout: float = 10.0) -> dict:
                published_calls.append((sc_slug, tok, snap))
                done_event.set()
                return {
                    "ok": True,
                    "slug": sc_slug,
                    "match_percent": snap["match_percent"],
                    "url": f"https://decompdecomp.xyz/projects/{sc_slug}",
                    "badge_url": "",
                    "card_url": "",
                }

            monkeypatch.setattr(site_config, "publish_showcase", bg_publish)
            rs = client.post("/api/save", json={"slug": "sample-rom"})
            assert rs.status_code == 200, rs.text
            assert rs.json().get("showcase_publishing") is True
            assert done_event.wait(5), "background showcase publish did not run"
            assert publish_token not in (root / "progress" / saves.MANIFEST).read_text(encoding="utf-8")
            assert publish_token not in (root / "progress" / save_readme.SUMMARY).read_text(encoding="utf-8")

            # Offline / failing auto-publish must NEVER fail /api/save!
            fail_event = threading.Event()

            def failing_publish(*args, **kwargs):
                fail_event.set()
                raise NetworkError("offline")

            monkeypatch.setattr(site_config, "publish_showcase", failing_publish)
            rs_off = client.post("/api/save", json={"slug": "sample-rom"})
            assert rs_off.status_code == 200, rs_off.text
            assert fail_event.wait(5)

            # clear_token deletes token and forces auto_publish=False.
            rcl = client.post("/api/showcase/config", json={"slug": "sample-rom", "clear_token": True})
            assert rcl.status_code == 200
            cleared = rcl.json()
            assert cleared["showcase_configured"] is False
            assert cleared["token_hint"] == ""
            assert cleared["auto_publish"] is False

            # After clearing token, /api/save does not trigger showcase_publishing.
            rs2 = client.post("/api/save", json={"slug": "sample-rom"})
            assert rs2.status_code == 200
            assert "showcase_publishing" not in rs2.json()

            # DECOMP_SITE_CONFIG=off surfaces enabled=False in /api/showcase/info.
            monkeypatch.setenv("DECOMP_SITE_CONFIG", "off")
            roff = client.get("/api/showcase/info", params={"slug": "sample-rom"})
            assert roff.status_code == 200
            assert roff.json()["enabled"] is False
    finally:
        manager.shutdown()
        # Let any background publish thread finish cleanly before tmp_path teardown.
        time.sleep(0.05)


def test_readme_embeds_showcase_card_only_when_slug_is_configured_and_refreshes_on_config(tmp_path, monkeypatch):
    """Unlinked saves stay 100% local; linking a showcase slug embeds the live decompdecomp.xyz card and badge."""
    monkeypatch.setenv("DECOMP_SITE_PROJECTS_URL", "https://decompdecomp.xyz/api/projects")
    net, root = _seed_rom_project(tmp_path / "rm")

    # 1. Default save without showcase slug: zero external image URLs in README.md, redesigned dark-carbon local SVG.
    saves.save(net, "sample-rom")
    readme_path = root / "progress" / "README.md"
    initial = readme_path.read_text(encoding="utf-8")
    assert "decompdecomp.xyz/api/card/" not in initial
    assert "decompdecomp-progress.svg" in initial
    assert "summary.json" in initial
    svg_text = (root / "progress" / save_readme.CARD).read_text(encoding="utf-8")
    assert "#1a1916" in svg_text and "#0f172a" not in svg_text

    # Add custom user notes outside the tagged blocks — they must survive showcase linking/unlinking.
    readme_path.write_text(initial + "\n## Custom Notes\nKeep these research notes.\n", encoding="utf-8")

    # 2. Setting showcase_slug via /api/showcase/config immediately refreshes README.md with card + badge.
    home = tmp_path / "rm" / ".decomp"
    home.mkdir(parents=True, exist_ok=True)
    secret = "test-readme-secret"
    mcp, manager, security, _quit = server.build(net, home, 6481, secret)
    app = mcp.streamable_http_app(transport_security=security, host="127.0.0.1")
    headers = {"User-Agent": f"{window.TOKEN_AGENT}{secret}", "X-Decomp": "1"}
    try:
        with TestClient(app, base_url="http://127.0.0.1:6481", headers=headers) as client:
            r_set = client.post("/api/showcase/config", json={"slug": "sample-rom", "showcase_slug": "sample-rom-live"})
            assert r_set.status_code == 200, r_set.text
            info = r_set.json()
            assert "https://decompdecomp.xyz/api/card/sample-rom-live" in info["card_markdown"]
            assert "https://decompdecomp.xyz/api/badge/sample-rom-live" in info["badge_markdown"]

            linked = readme_path.read_text(encoding="utf-8")
            assert "[![Sample ROM progress](https://decompdecomp.xyz/api/card/sample-rom-live)](https://decompdecomp.xyz/projects/sample-rom-live)" in linked
            assert "[![decompdecomp](https://decompdecomp.xyz/api/badge/sample-rom-live)](https://decompdecomp.xyz/projects/sample-rom-live)" in linked
            assert "decompdecomp-progress.svg" in linked
            assert linked.endswith("## Custom Notes\nKeep these research notes.\n")

            # 3. Clearing showcase_slug removes the remote card and keeps user notes intact.
            r_clr = client.post("/api/showcase/config", json={"slug": "sample-rom", "showcase_slug": ""})
            assert r_clr.status_code == 200
            assert r_clr.json()["card_markdown"] == ""
            unlinked = readme_path.read_text(encoding="utf-8")
            assert "decompdecomp.xyz/api/card/" not in unlinked
            assert "decompdecomp-progress.svg" in unlinked
            assert unlinked.endswith("## Custom Notes\nKeep these research notes.\n")
    finally:
        manager.shutdown()


def test_refresh_readme_waits_for_in_flight_progress_sync_lock(tmp_path, monkeypatch):
    """Linking a showcase slug while Progress.sync() is mid-flight waits for the per-project progress lock
    so the stale sync cannot overwrite the freshly linked README card."""
    monkeypatch.setenv("DECOMP_SITE_PROJECTS_URL", "https://decompdecomp.xyz/api/projects")
    net, root = _seed_rom_project(tmp_path / "rm")
    saves.save(net, "sample-rom")
    readme_path = root / "progress" / "README.md"
    stale_proj = net.store.one("SELECT * FROM projects WHERE slug=?", "sample-rom")

    # Simulate a showcase slug saved in SQLite while a background Progress.sync() holds the project lock
    # with a stale `proj` row and writes README.md just before releasing the lock.
    with net.store.tx() as db:
        cfg = json.loads(stale_proj["config"])
        cfg["showcase"] = {"slug": "sample-rom-live"}
        db.execute("UPDATE projects SET config=? WHERE id=?", (json.dumps(cfg), stale_proj["id"]))

    holding, done = threading.Event(), threading.Event()
    result = {"ok": False}

    def stale_sync():
        with net.progress._project_lock("sample-rom"):
            holding.set()
            time.sleep(0.15)
            save_readme.update(net, stale_proj, root / "progress", readme_path.read_text(encoding="utf-8"), 1)

    def refresh():
        result["ok"] = saves.refresh_readme_if_present(net, "sample-rom")
        done.set()

    t_sync = threading.Thread(target=stale_sync)
    t_sync.start()
    assert holding.wait(timeout=2)
    t_refresh = threading.Thread(target=refresh)
    t_refresh.start()
    t_sync.join(timeout=3)
    t_refresh.join(timeout=3)
    assert done.is_set() and result["ok"] is True
    final_readme = readme_path.read_text(encoding="utf-8")
    assert "[![Sample ROM progress](https://decompdecomp.xyz/api/card/sample-rom-live)](https://decompdecomp.xyz/projects/sample-rom-live)" in final_readme

