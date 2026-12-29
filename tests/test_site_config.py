"""Live config from decompdecomp.xyz (/api/app-config), community showcase (/api/projects), and site/consoles.json.

All tests are strictly offline: network fetches are stubbed and cache files live in tmp_path.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import time
import urllib.error
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from decompnet import __version__, consoles, toolchains
from decompnet.app import engine, server, site_config, updates, window


@pytest.fixture(autouse=True)
def isolated_site_config(tmp_path, monkeypatch):
    monkeypatch.setenv("DECOMP_SITE_CONFIG", "on")
    monkeypatch.setenv("DECOMP_UPDATES", "on")
    monkeypatch.setenv("DECOMP_HOME", str(tmp_path / "decomp-home"))
    monkeypatch.delenv("DECOMP_SITE_CONFIG_URL", raising=False)
    monkeypatch.delenv("DECOMP_SITE_PROJECTS_URL", raising=False)
    monkeypatch.setattr(site_config, "cache_file", lambda: tmp_path / "site_config.json")
    updates.configure_checking(None)
    site_config.reset_cache()
    yield tmp_path / "site_config.json"
    updates.configure_checking(None)
    site_config.reset_cache()


def _sample_payload(**overrides) -> dict:
    sha = hashlib.sha256(b"open-source-archive").hexdigest()
    newer = ".".join(str(x + (1 if i == 2 else 0)) for i, x in enumerate(updates.version_key(__version__)[:3]))
    base = {
        "schema_version": 1,
        "mirror_base_url": "https://mirror2.decompdecomp.xyz",
        "platforms": {
            "ps": {
                "status": "supported",
                "status_label": "Supported",
                "note": "PSY-Q compilers verified.",
            },
            "ps4": {
                "status": "new",
                "status_label": "New",
                "note": "Linux x86-64 only.",
            },
            "3ds": {
                "status": "supported",
                "status_label": "Supported",
                "note": "Should not promote public-only console.",
            },
        },
        "announcement": {
            "id": 7,
            "message": "New release is out.",
            "link_label": "Release notes",
            "link_url": "https://decompdecomp.xyz/releases",
            "tone": "highlight",
        },
        "latest_update": {
            "title": "New release highlights",
            "version": newer,
            "notes": ["Faster PC compiles", "PSP on macOS"],
            "url": "https://decompdecomp.xyz/updates/new-release",
        },
        "mirrors": [
            {
                "url": "https://alt-mirror.decompdecomp.xyz/wibo.tar.gz",
                "sha256": sha,
            },
            {
                "url": "http://insecure.example/wibo.tar.gz",
                "sha256": sha,
            },
        ],
    }
    base.update(overrides)
    return base


def test_disabled_env_returns_empty_and_skips_fetch(monkeypatch):
    monkeypatch.setenv("DECOMP_SITE_CONFIG", "off")
    called = []
    monkeypatch.setattr(site_config, "_fetch_bytes", lambda url: called.append(url) or b"{}")
    assert site_config.refresh(force=True) == {}
    assert site_config.load() == {}
    assert site_config.fetch_community_projects() == []
    assert called == []


@pytest.mark.parametrize("bad_url", [
    "",
    "   ",
    "http://insecure.example/f",
    "javascript:alert(1)",
    "file:///etc/passwd",
    "https://mirror.example/a b",
    "https://mirror.example/a\nb",
    "https://mirror.example/a\x7fb",
    "https://mirror.example/caf\u00e9",
    "https://mirror.example:abc/f",
    "https://mirror.example:0/f",
    "https://mirror.example:70000/f",
    "https://mirror.example:/f",
    "https://[bad",
    "https://bad]/f",
    "https://user:pass@mirror.example/f",
    "https://@mirror.example/f",
])
def test_safe_https_url_rejects_malformed_and_unsafe_urls(bad_url):
    assert site_config._safe_https_url(bad_url) is None


def test_sanitize_rejects_bad_schema_and_keeps_valid_entries_beside_malformed_urls():
    assert site_config._sanitize({"schema_version": 99}) is None
    assert site_config._sanitize("not-a-dict") is None

    valid_sha = "a" * 64
    clean = site_config._sanitize({
        "schema_version": 1,
        "mirror_base_url": "https://[bad",
        "announcement": {
            "id": 3,
            "message": "Hello",
            "link_label": "Click",
            "link_url": "https://[bad",
            "tone": "unknown-tone",
        },
        "latest_update": {
            "title": "Update",
            "version": "1.0.99",
            "notes": ["Note 1"],
            "url": "https://mirror.example:abc/u",
        },
        "mirrors": [
            {"url": "file:///etc/passwd", "sha256": valid_sha},
            {"url": "https://[bad", "sha256": valid_sha},
            {"url": "https://mirror.example:abc/f", "sha256": valid_sha},
            {"url": "https://mirror.example/caf\u00e9", "sha256": valid_sha},
            {"url": "https://mirror.example/with space", "sha256": valid_sha},
            {"url": "https://files.decompdecomp.xyz/a.tgz", "sha256": "not-hex"},
            {"url": "https://files.decompdecomp.xyz/good.tgz", "sha256": valid_sha},
        ],
    })
    assert clean is not None
    assert clean["mirror_base_url"] is None
    assert clean["announcement"]["message"] == "Hello"
    assert clean["announcement"]["link_url"] is None
    assert clean["announcement"]["link_label"] is None
    assert clean["announcement"]["tone"] == "highlight"
    assert clean["latest_update"]["url"] is None
    assert clean["latest_update"]["notes"] == ["Note 1"]
    assert clean["mirrors"] == [{"url": "https://files.decompdecomp.xyz/good.tgz", "sha256": valid_sha}]

    # mirror_base_url also rejects bad ports, spaces, non-ASCII, and queries.
    for bad_base in (
        "https://mirror.example:abc",
        "https://mirror.example/a b",
        "https://mirror.example/caf\u00e9",
        "https://mirror.example/path?x=1",
    ):
        res = site_config._sanitize({"schema_version": 1, "mirror_base_url": bad_base})
        assert res is not None and res["mirror_base_url"] is None


def test_refresh_caches_survives_http_exceptions_and_ignores_future_clock(isolated_site_config, monkeypatch):
    payload = _sample_payload()
    fetches = []

    def fake_fetch(url: str) -> bytes:
        fetches.append(url)
        return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(site_config, "_fetch_bytes", fake_fetch)
    data = site_config.refresh()
    assert len(fetches) == 1
    assert isolated_site_config.is_file()
    assert data["announcement"]["id"] == 7

    # Second call within TTL uses cache without fetching.
    assert site_config.refresh()["announcement"]["id"] == 7
    assert len(fetches) == 1

    # IncompleteRead (http.client.HTTPException) must never escape refresh().
    def truncated(url: str) -> bytes:
        raise http.client.IncompleteRead(b"partial")

    monkeypatch.setattr(site_config, "_fetch_bytes", truncated)
    still = site_config.refresh(force=True)
    assert still["announcement"]["id"] == 7

    # A future _fetched_at timestamp on disk must not block refreshing.
    on_disk = json.loads(isolated_site_config.read_text(encoding="utf-8"))
    on_disk["_fetched_at"] = time.time() + 86400
    isolated_site_config.write_text(json.dumps(on_disk), encoding="utf-8")
    site_config.reset_cache()
    monkeypatch.setattr(site_config, "_fetch_bytes", fake_fetch)
    site_config.refresh()
    assert len(fetches) == 2


def test_expired_cache_is_ignored_while_recent_stale_cache_still_works(isolated_site_config, monkeypatch):
    payload = _sample_payload()
    monkeypatch.setattr(site_config, "_fetch_bytes", lambda url: json.dumps(payload).encode("utf-8"))
    site_config.refresh(force=True)

    # A cache from 1970 (epoch 0) is expired and ignored.
    on_disk = json.loads(isolated_site_config.read_text(encoding="utf-8"))
    on_disk["_fetched_at"] = 0.0
    isolated_site_config.write_text(json.dumps(on_disk), encoding="utf-8")
    site_config.reset_cache()
    assert site_config.load() == {}
    assert site_config.announcement() is None
    assert site_config.mirror_base_url() is None

    # A cache older than MAX_CACHE_AGE is also expired and ignored.
    on_disk["_fetched_at"] = time.time() - site_config.MAX_CACHE_AGE - 60
    isolated_site_config.write_text(json.dumps(on_disk), encoding="utf-8")
    site_config.reset_cache()
    assert site_config.load() == {}

    # A cache past TTL (1h) but within MAX_CACHE_AGE (24h) still serves offline reads.
    on_disk["_fetched_at"] = time.time() - (site_config.TTL + 60)
    isolated_site_config.write_text(json.dumps(on_disk), encoding="utf-8")
    site_config.reset_cache()
    assert site_config.load()["announcement"]["id"] == 7


def test_opt_out_ignores_existing_disk_cache(isolated_site_config, tmp_path, monkeypatch):
    payload = _sample_payload()
    sha = payload["mirrors"][0]["sha256"]
    monkeypatch.setattr(site_config, "_fetch_bytes", lambda url: json.dumps(payload).encode("utf-8"))
    site_config.refresh(force=True)
    assert site_config.announcement() is not None
    assert site_config.mirror_base_url() == "https://mirror2.decompdecomp.xyz"
    assert site_config.extra_mirrors(sha)

    # Turning off "Look for updates" in settings.json immediately stops using cached feed data.
    settings_path = tmp_path / "decomp-home" / ".decomp" / "settings.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps({"check_updates": False}), encoding="utf-8")
    assert site_config.load() == {}
    assert site_config.announcement() is None
    assert site_config.mirror_base_url() is None
    assert site_config.extra_mirrors(sha) == []
    ps = site_config.apply_console_overrides(consoles.get("ps").describe())
    assert ps["status"] == consoles.get("ps").status
    assert ps["status_note"] == ""


def test_apply_console_overrides_matches_ps_and_preserves_public_and_note_only(monkeypatch):
    payload = _sample_payload()
    payload["platforms"]["n64"] = {"note": "New compiler mirror live."}
    payload["platforms"]["gc"] = {"status": "unknown-value", "note": "Check dtk version."}
    monkeypatch.setattr(site_config, "_fetch_bytes", lambda url: json.dumps(payload).encode("utf-8"))
    site_config.refresh(force=True)

    ps_raw = consoles.get("ps").describe()
    ps_copy = dict(ps_raw)
    ps = site_config.apply_console_overrides(ps_raw)
    assert ps_raw == ps_copy  # never mutates caller's dict
    assert ps["status"] == "supported"
    assert ps["status_label"] == "Supported"
    assert "status_kind" not in ps
    assert ps["status_note"] == "PSY-Q compilers verified."

    ps4 = site_config.apply_console_overrides(consoles.get("ps4").describe())
    assert ps4["status"] == "new"
    assert ps4["status_label"] == "New"

    # Note-only override on N64 preserves built-in "recommended" status and label.
    n64 = site_config.apply_console_overrides(consoles.get("n64").describe())
    assert n64["status"] == consoles.RECOMMENDED
    assert n64["status_label"] == "Recommended"
    assert n64["status_note"] == "New compiler mirror live."

    # Invalid status value is ignored while keeping the note and built-in status.
    gc = site_config.apply_console_overrides(consoles.get("gc").describe())
    assert gc["status"] == consoles.get("gc").status
    assert gc["status_note"] == "Check dtk version."

    # Public-only console (mode == "") is never promoted by site overrides.
    n3ds = site_config.apply_console_overrides(consoles.get("3ds").describe())
    assert n3ds["status"] == consoles.PUBLIC
    assert n3ds["status_note"] == ""


def test_release_check_fetches_notes_on_cold_cache_and_enriches_cached_status(isolated_site_config, monkeypatch):
    payload = _sample_payload()
    newer = payload["latest_update"]["version"]
    feed_calls = []

    def fake_feed(url: str) -> bytes:
        feed_calls.append(url)
        return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(site_config, "_fetch_bytes", fake_feed)
    monkeypatch.setattr(updates, "_get", lambda url, timeout=15: f'VERSION="{newer}"\n'.encode())

    # 1. Cold cache (GUI's 4s check before watch_updates runs): fetches feed synchronously and returns notes.
    found = updates._check_release({"repo": updates.REPO, "version": __version__})
    assert found["available"] is True
    assert found["notes"] == ["Faster PC compiles", "PSP on macOS"]
    assert found["link"] == "https://decompdecomp.xyz/updates/new-release"
    assert len(feed_calls) == 1

    # 2. When the user opted out of "Look for updates", release check does not contact site_config.
    isolated_site_config.unlink(missing_ok=True)
    site_config.reset_cache()
    feed_calls.clear()
    updates.configure_checking(lambda: False)
    opt_out = updates._check_release({"repo": updates.REPO, "version": __version__})
    assert opt_out["available"] is True
    assert opt_out["notes"] == []
    assert feed_calls == []

    # 3. Cached release result picks up notes dynamically once the feed arrives later (not stuck for 3h).
    updates.configure_checking(lambda: True)
    isolated_site_config.unlink(missing_ok=True)
    site_config.reset_cache()
    monkeypatch.setattr(site_config, "_fetch_bytes", lambda url: (_ for _ in ()).throw(urllib.error.URLError("down")))
    updater = updates.Updater(lambda: None, 0, "")
    first = updater.status(refresh=False)
    assert first["available"] is True
    assert first["notes"] == []
    assert first["link"].endswith("/commits/main")

    # Feed recovers later; GitHub is not re-queried, yet status() returns the release notes and link.
    monkeypatch.setattr(site_config, "_fetch_bytes", fake_feed)
    site_config.refresh(force=True)
    monkeypatch.setattr(updates, "_get", lambda url, timeout=15: (_ for _ in ()).throw(AssertionError("should use cache")))
    second = updater.status(refresh=False)
    assert second["available"] is True
    assert second["notes"] == ["Faster PC compiles", "PSP on macOS"]
    assert second["link"] == "https://decompdecomp.xyz/updates/new-release"


def test_toolchains_uses_live_mirrors_and_falls_back_on_malformed_mirror_errors(tmp_path, monkeypatch):
    blob = b"open-source-archive"
    sha = hashlib.sha256(blob).hexdigest()
    payload = _sample_payload()
    monkeypatch.setattr(site_config, "_fetch_bytes", lambda url: json.dumps(payload).encode("utf-8"))
    site_config.refresh(force=True)

    monkeypatch.delenv("DECOMPNET_MIRROR_URL", raising=False)
    tried: list[str] = []

    def fake_download(url: str, dest: Path, log) -> None:
        tried.append(url)
        if url.startswith("https://mirror2.decompdecomp.xyz/"):
            raise urllib.error.URLError("primary down")
        dest.write_bytes(blob)

    monkeypatch.setattr(toolchains, "_download", fake_download)
    out = tmp_path / "wibo.tar.gz"
    toolchains._download_with_mirror("https://upstream.example/wibo.tar.gz", out, lambda _: None, sha256=sha)
    assert out.read_bytes() == blob
    assert tried == [
        f"https://mirror2.decompdecomp.xyz/toolchains/sha256/{sha}/wibo.tar.gz",
        "https://alt-mirror.decompdecomp.xyz/wibo.tar.gz",
    ]

    # Defense in depth: even if malformed mirror URLs reach _download_with_mirror, InvalidURL,
    # UnicodeEncodeError, and ValueError all fall through cleanly to upstream.
    monkeypatch.setenv("DECOMPNET_MIRROR_URL", "https://mirror.example:abc")
    monkeypatch.setattr(site_config, "extra_mirrors", lambda _: [
        "https://mirror.example/a b",
        "https://mirror.example/caf\u00e9",
        "https://[bad",
    ])
    tried.clear()

    def failing_mirrors(url: str, dest: Path, log) -> None:
        tried.append(url)
        if ":abc/" in url or "a b" in url:
            raise http.client.InvalidURL("malformed mirror URL")
        if "caf\u00e9" in url:
            raise UnicodeEncodeError("ascii", url, 0, 1, "non-ascii")
        if "[bad" in url:
            raise ValueError("Invalid IPv6 URL")
        dest.write_bytes(blob)

    monkeypatch.setattr(toolchains, "_download", failing_mirrors)
    out_fallback = tmp_path / "fallback.tar.gz"
    toolchains._download_with_mirror("https://upstream.example/wibo.tar.gz", out_fallback, lambda _: None, sha256=sha)
    assert out_fallback.read_bytes() == blob
    assert tried[-1] == "https://upstream.example/wibo.tar.gz"
    assert len(tried) == 5

    # Proprietary toolchains NEVER use mirrors.
    monkeypatch.delenv("DECOMPNET_MIRROR_URL", raising=False)
    tried.clear()
    out_prop = tmp_path / "prop.tar.gz"
    toolchains._download_with_mirror(
        "https://upstream.example/prop.tar.gz", out_prop, lambda _: None, sha256=sha, proprietary=True,
    )
    assert tried == ["https://upstream.example/prop.tar.gz"]

    # Whitespace-only DECOMPNET_MIRROR_URL disables both primary and extra mirrors.
    tried.clear()
    monkeypatch.setenv("DECOMPNET_MIRROR_URL", "   ")
    out_nomirror = tmp_path / "nomirror.tar.gz"
    toolchains._download_with_mirror("https://upstream.example/wibo.tar.gz", out_nomirror, lambda _: None, sha256=sha)
    assert tried == ["https://upstream.example/wibo.tar.gz"]


def test_site_manifest_covers_all_consoles_and_matches_checked_in_file():
    manifest = consoles.site_manifest()
    assert manifest["schema_version"] == 1
    ids = [c["id"] for c in manifest["consoles"]]
    assert ids == [c.id for c in consoles.CONSOLES]
    for c in manifest["consoles"]:
        for comp in c["compilers"]:
            assert "own-" not in comp["id"]

    manifest_file = Path(__file__).resolve().parent.parent / "site" / "consoles.json"
    assert manifest_file.is_file(), "site/consoles.json must be kept up to date via `python -m decompnet.consoles --write`"
    assert json.loads(manifest_file.read_text(encoding="utf-8")) == manifest


def test_api_state_update_check_now_opt_out_and_community_projects(tmp_path, monkeypatch):
    payload = _sample_payload()
    newer = payload["latest_update"]["version"]
    projects_payload = {
        "schema_version": 1,
        "projects": [
            {
                "slug": "demo-n64",
                "title": "Demo 64",
                "platform": "n64",
                "platform_name": "Nintendo 64",
                "repo_url": "https://github.com/decompteam/demo-n64",
                "description": "Test project",
                "match_percent": 42.5,
                "status": "active",
                "url": "https://decompdecomp.xyz/projects/demo-n64",
            },
            {
                "slug": "bad-http",
                "title": "Bad URL",
                "repo_url": "http://insecure.example/repo",
            },
            {
                "slug": "bad-bracket",
                "title": "Malformed IPv6 URL",
                "repo_url": "https://[bad",
            },
        ],
    }

    fetched_urls: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched_urls.append(url)
        if url.endswith("/api/projects"):
            return json.dumps(projects_payload).encode("utf-8")
        return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(site_config, "_fetch_bytes", fake_fetch)
    monkeypatch.setattr(updates, "_get", lambda url, timeout=15: f'VERSION="{newer}"\n'.encode())

    home = tmp_path / "home"
    home.mkdir()
    net = engine.RomNetwork(home / "app.db", home)
    secret = "test-secret"
    mcp, manager, security, _quit = server.build(net, home, 6474, secret)
    app = mcp.streamable_http_app(transport_security=security, host="127.0.0.1")
    headers = {"User-Agent": f"{window.TOKEN_AGENT}{secret}", "X-Decomp": "1"}

    try:
        with TestClient(app, base_url="http://127.0.0.1:6474", headers=headers) as client:
            # Initial GET /api/update (GUI's 4s check, cold cache) gets release notes immediately.
            first_upd = client.get("/api/update")
            assert first_upd.status_code == 200
            first_body = first_upd.json()
            assert first_body["available"] is True
            assert first_body["notes"] == ["Faster PC compiles", "PSP on macOS"]
            assert first_body["link"] == "https://decompdecomp.xyz/updates/new-release"

            # "Check now" refreshes site_config synchronously before answering, picking up updated notes without racing.
            payload["latest_update"]["notes"] = ["Updated highlight"]
            upd = client.get("/api/update?refresh=1")
            assert upd.status_code == 200
            upd_body = upd.json()
            assert upd_body["available"] is True
            assert upd_body["notes"] == ["Updated highlight"]
            assert upd_body["link"] == "https://decompdecomp.xyz/updates/new-release"

            st = client.get("/api/state").json()
            assert st["site_announcement"]["message"] == "New release is out."
            ps = next(c for c in st["consoles"] if c["id"] == "ps")
            assert ps["status"] == "supported"
            assert ps["status_label"] == "Supported"
            assert "status_kind" not in ps
            assert ps["status_note"] == "PSY-Q compilers verified."

            # Turning off "Look for updates" immediately hides cached site_config data in /api/state.
            assert client.post("/api/settings", json={"check_updates": False}).json()["check_updates"] is False
            st_off = client.get("/api/state").json()
            assert st_off["site_announcement"] is None
            ps_off = next(c for c in st_off["consoles"] if c["id"] == "ps")
            assert ps_off["status"] == consoles.get("ps").status
            assert ps_off["status_note"] == ""

            # Community projects skips malformed URLs, sanitizes Phase 2 metadata, and omits unused fields (status).
            cp = client.get("/api/community-projects")
            assert cp.status_code == 200
            body = cp.json()
            assert body["error"] is None
            assert len(body["projects"]) == 1
            assert body["projects"][0] == {
                "slug": "demo-n64",
                "title": "Demo 64",
                "kind": "project",
                "platform": "n64",
                "platform_name": "Nintendo 64",
                "repo_url": "https://github.com/decompteam/demo-n64",
                "description": "Test project",
                "match_percent": 42.5,
                "matched_functions": None,
                "total_functions": None,
                "matched_bytes": None,
                "total_bytes": None,
                "compiler": "",
                "rebuild_verified": False,
                "stars": None,
                "last_commit_at": "",
                "url": "https://decompdecomp.xyz/projects/demo-n64",
            }
            assert "status" not in body["projects"][0]

            # DECOMP_SITE_CONFIG=off stops /api/community-projects from making any HTTP call.
            fetched_urls.clear()
            monkeypatch.setenv("DECOMP_SITE_CONFIG", "off")
            cp_off = client.get("/api/community-projects")
            assert cp_off.status_code == 200
            assert cp_off.json()["projects"] == []
            assert cp_off.json()["error"]
            assert fetched_urls == []
    finally:
        manager.shutdown()
