"""Live advisory config from decompdecomp.xyz (/api/app-config) and on-demand community catalog (/api/projects).

Lets maintainers publish optional announcement banners, release highlights ("What's new"), deliberate console status
overrides/notes, and verified open-source mirror URLs without waiting for an app release.

Safety and offline rules:
- Strictly non-blocking: refreshed from life.watch_updates() when "Look for updates" is enabled; reads always come
  from the in-memory / on-disk cache and return {} when offline or disabled (DECOMP_SITE_CONFIG=off).
- Strictly advisory: never installs code, never bypasses proprietary compiler consent, and never relaxes SHA-256
  verification (toolchains.py verifies every downloaded mirror archive against its local pinned sha256).
- Only https:// URLs are accepted for announcement links, release links, community repos, and mirrors.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from .. import __version__, toolchains
from ..network import NetworkError

DEFAULT_SITE_ORIGIN = "https://decompdecomp.xyz"
DEFAULT_URL = f"{DEFAULT_SITE_ORIGIN}/api/app-config"
DEFAULT_PROJECTS_URL = f"{DEFAULT_SITE_ORIGIN}/api/projects"
TTL = 3600  # refresh at most once an hour unless asked explicitly
MAX_CACHE_AGE = 24 * 3600  # expire cached notices/mirrors after 24h so withdrawn entries don't linger forever
TIMEOUT = 6  # short timeout so a slow network never stalls anything
SCHEMA_VERSION = 1

VALID_STATUSES = frozenset({"recommended", "supported", "beta", "new"})
VALID_TONES = frozenset({"highlight", "info", "warning"})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
# Strict ASCII DNS hostname / IPv4 literal: no brackets, spaces, credentials, or empty labels.
_HOST_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*$"
)
_SLUG_RE = re.compile(r"^[a-z0-9-]{1,64}$")
_SAFE_CATALOG_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_TILE_MAP_RE = re.compile(r"^[maos]{1,1200}$")
_TILE_CODE = {"matched": "m", "attempt": "a", "open": "o", "aside": "s"}
_TILE_ORDER = ("m", "a", "o", "s")

_LOCK = threading.Lock()
_CACHE: dict | None = None
_CACHE_PATH: Path | None = None
_FETCHED_AT: float = 0.0
_REFRESHING: bool = False
_REQ_TIMEOUT = threading.local()


def _flag_enabled() -> bool:
    flag = os.environ.get("DECOMP_SITE_CONFIG", "").strip().lower()
    return flag not in ("0", "off", "false", "no")


def enabled() -> bool:
    """Whether fetching live config is allowed. Off in tests (tests/conftest.py) and when DECOMP_SITE_CONFIG=off."""
    return _flag_enabled() and bool(config_url())


def projects_enabled() -> bool:
    """Whether on-demand community catalog lookup (/api/projects) is allowed."""
    return _flag_enabled() and bool(projects_url())


def _updates_allowed() -> bool:
    """Whether the user's "Look for updates" setting (and DECOMP_UPDATES) allows reading or fetching live config."""
    from . import updates

    return updates.checking()


def config_url() -> str:
    """The JSON feed URL to read (override with DECOMP_SITE_CONFIG_URL; empty disables fetching)."""
    raw = os.environ.get("DECOMP_SITE_CONFIG_URL", DEFAULT_URL)
    return _safe_https_url(raw) or ""


def projects_url() -> str:
    """The public community showcase URL (override with DECOMP_SITE_PROJECTS_URL)."""
    raw = os.environ.get("DECOMP_SITE_PROJECTS_URL", DEFAULT_PROJECTS_URL)
    return _safe_https_url(raw) or ""


def site_origin() -> str:
    """Base https://<host>[:port] of the showcase site, respecting test URL overrides."""
    candidates: list[str] = []
    if "DECOMP_SITE_PROJECTS_URL" in os.environ:
        candidates.append(projects_url())
    if "DECOMP_SITE_CONFIG_URL" in os.environ:
        candidates.append(config_url())
    candidates.extend((projects_url(), config_url(), DEFAULT_SITE_ORIGIN))
    for candidate in candidates:
        clean = _safe_https_url(candidate)
        if not clean:
            continue
        parsed = urllib.parse.urlsplit(clean)
        return f"https://{parsed.netloc.lower()}"
    return DEFAULT_SITE_ORIGIN


def cache_file() -> Path:
    """Where the last good response lives on disk (outside uv's tool venv, beside install.json)."""
    return toolchains.data_dir() / "site_config.json"


def reset_cache() -> None:
    """Clear the in-memory cache (for tests switching DECOMP_HOME / DECOMPNET_DATA)."""
    global _CACHE, _CACHE_PATH, _FETCHED_AT, _REFRESHING
    with _LOCK:
        _CACHE = None
        _CACHE_PATH = None
        _FETCHED_AT = 0.0
        _REFRESHING = False


def _safe_https_url(raw: object) -> str | None:
    """Strictly validate an https:// URL so malformed addresses never raise or break urllib/http.client."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > 512 or not text.isascii():
        return None
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in text):
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != "https":
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = parsed.hostname
    if not host or not _HOST_RE.match(host):
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    expected_netloc = f"{host}:{port}" if port is not None else host
    if parsed.netloc.lower() != expected_netloc:
        return None
    return text


def _sanitize(raw: object) -> dict | None:
    """Validate and trim a raw JSON response from /api/app-config. Returns None if unusable."""
    if not isinstance(raw, dict):
        return None
    if raw.get("schema_version") != SCHEMA_VERSION:
        return None

    platforms: dict[str, dict] = {}
    raw_platforms = raw.get("platforms")
    if isinstance(raw_platforms, dict):
        for pid, entry in raw_platforms.items():
            if not isinstance(pid, str) or not isinstance(entry, dict):
                continue
            key = pid.strip().lower()
            if not key or len(key) > 32:
                continue
            status = str(entry.get("status") or "").strip().lower()
            label = str(entry.get("status_label") or "").strip()[:40]
            note = str(entry.get("note") or "").strip()[:240]
            clean_entry: dict[str, str] = {}
            # Only override status when the feed explicitly gives a valid status; note-only entries preserve built-in status.
            if status in VALID_STATUSES:
                clean_entry["status"] = status
                clean_entry["status_label"] = label or status.capitalize()
            elif label:
                clean_entry["status_label"] = label
            if note:
                clean_entry["note"] = note
            if clean_entry:
                platforms[key] = clean_entry

    announcement: dict | None = None
    raw_ann = raw.get("announcement")
    if isinstance(raw_ann, dict):
        msg = str(raw_ann.get("message") or "").strip()[:280]
        if msg:
            ann_id = raw_ann.get("id")
            tone = str(raw_ann.get("tone") or "highlight").strip().lower()
            if tone not in VALID_TONES:
                tone = "highlight"
            link_url = _safe_https_url(raw_ann.get("link_url"))
            link_label = str(raw_ann.get("link_label") or "").strip()[:48] or None
            announcement = {
                "id": int(ann_id) if isinstance(ann_id, int) and not isinstance(ann_id, bool) else 0,
                "message": msg,
                "link_label": link_label if link_url else None,
                "link_url": link_url,
                "tone": tone,
            }

    latest_update: dict | None = None
    raw_upd = raw.get("latest_update")
    if isinstance(raw_upd, dict):
        title = str(raw_upd.get("title") or "").strip()[:140]
        url = _safe_https_url(raw_upd.get("url"))
        raw_notes = raw_upd.get("notes")
        notes = [
            str(n).strip()[:140]
            for n in (raw_notes if isinstance(raw_notes, list) else [])
            if isinstance(n, str) and n.strip()
        ][:6]
        version = str(raw_upd.get("version") or "").strip().lstrip("vV")[:40]
        if title and (notes or url):
            latest_update = {
                "title": title,
                "version": version,
                "notes": notes,
                "url": url,
            }

    mirrors: list[dict] = []
    raw_mirrors = raw.get("mirrors")
    if isinstance(raw_mirrors, list):
        for item in raw_mirrors[:200]:
            if not isinstance(item, dict):
                continue
            url = _safe_https_url(item.get("url"))
            sha = str(item.get("sha256") or "").strip().lower()
            if not url or not _HEX64.match(sha):
                continue
            mirrors.append({"url": url, "sha256": sha})

    mirror_base = _safe_https_url(raw.get("mirror_base_url"))
    if mirror_base and ("?" in mirror_base or "#" in mirror_base):
        mirror_base = None

    return {
        "schema_version": SCHEMA_VERSION,
        "mirror_base_url": mirror_base.rstrip("/") if mirror_base else None,
        "platforms": platforms,
        "announcement": announcement,
        "latest_update": latest_update,
        "mirrors": mirrors,
    }


def _read_disk(path: Path) -> tuple[dict, float]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        fetched_at = float(raw.get("_fetched_at", 0.0)) if isinstance(raw, dict) else 0.0
        clean = _sanitize(raw)
        if clean is not None:
            return clean, fetched_at
    except (OSError, ValueError, TypeError):
        pass
    return {}, 0.0


def _write_disk(path: Path, data: dict, fetched_at: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    payload = {**data, "_fetched_at": fetched_at}
    try:
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _is_fresh(now: float, fetched_at: float, max_age: float = TTL) -> bool:
    """Fresh only when fetched in the past within max_age: a future clock jump never blocks refreshes."""
    age = now - fetched_at
    return 0.0 <= age < max_age


def _is_usable(now: float, fetched_at: float) -> bool:
    """Usable only within MAX_CACHE_AGE: expired or future-dated caches are ignored."""
    age = now - fetched_at
    return 0.0 <= age < MAX_CACHE_AGE


def is_fresh(max_age: float = TTL) -> bool:
    """Whether a valid cached feed was fetched within `max_age` seconds."""
    if not enabled() or not _updates_allowed():
        return False
    load()
    with _LOCK:
        return bool(_CACHE) and _is_fresh(time.time(), _FETCHED_AT, max_age)


def load() -> dict:
    """Return the cached live config immediately without performing network I/O.

    Returns {} when live config or "Look for updates" is disabled, or when the cache is expired.
    """
    global _CACHE, _CACHE_PATH, _FETCHED_AT
    if not enabled() or not _updates_allowed():
        return {}
    path = cache_file()
    now = time.time()
    with _LOCK:
        if _CACHE is not None and _CACHE_PATH == path:
            return _CACHE if _is_usable(now, _FETCHED_AT) else {}
        data, fetched_at = _read_disk(path)
        _CACHE = data
        _CACHE_PATH = path
        _FETCHED_AT = fetched_at
        return data if _is_usable(now, fetched_at) else {}


def _fetch_bytes(url: str) -> bytes:
    timeout = getattr(_REQ_TIMEOUT, "value", TIMEOUT)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"decompdecomp/{__version__} (site-config)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout, context=toolchains._tls()) as resp:
        return resp.read(512 * 1024)  # cap at 512 KiB


def refresh(force: bool = False, timeout: float | None = None) -> dict:
    """Fetch fresh config when stale (or forced), atomically caching it on disk. Never raises."""
    global _CACHE, _CACHE_PATH, _FETCHED_AT
    if not enabled() or not _updates_allowed():
        return {}
    url = config_url()
    if not url:
        return {}

    cached = load()
    now = time.time()
    with _LOCK:
        if not force and _CACHE and _is_fresh(now, _FETCHED_AT):
            return _CACHE

    prev_timeout = getattr(_REQ_TIMEOUT, "value", None)
    if timeout is not None:
        _REQ_TIMEOUT.value = timeout
    try:
        raw = json.loads(_fetch_bytes(url).decode("utf-8", "replace"))
        clean = _sanitize(raw)
        if clean is None:
            raise ValueError("site config payload did not match schema v1")
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError):
        return cached
    finally:
        if prev_timeout is None:
            try:
                delattr(_REQ_TIMEOUT, "value")
            except AttributeError:
                pass
        else:
            _REQ_TIMEOUT.value = prev_timeout

    path = cache_file()
    fetched_at = time.time()
    try:
        _write_disk(path, clean, fetched_at)
    except OSError:
        pass
    with _LOCK:
        _CACHE = clean
        _CACHE_PATH = path
        _FETCHED_AT = fetched_at
    return clean


def refresh_async(force: bool = False) -> None:
    """Trigger a background refresh if enabled and stale (or forced). At most one thread runs at a time."""
    global _REFRESHING
    if not enabled() or not _updates_allowed():
        return
    load()
    with _LOCK:
        if _REFRESHING:
            return
        if not force and _CACHE and _is_fresh(time.time(), _FETCHED_AT):
            return
        _REFRESHING = True

    def _run() -> None:
        global _REFRESHING
        try:
            refresh(force=force)
        finally:
            with _LOCK:
                _REFRESHING = False

    threading.Thread(target=_run, daemon=True, name="site-config-refresh").start()


def _default_label(status: str) -> str:
    return status.capitalize() if status in VALID_STATUSES else ""


def apply_console_overrides(described: dict) -> dict:
    """Overlay live console status badge and note from site_config onto a Console.describe() dict.

    Never mutates the input dict and never promotes a public-only console (mode == '') into a startable status.
    """
    out = dict(described)
    base_status = str(out.get("status") or "")
    out.setdefault("status_label", _default_label(base_status))
    out.setdefault("status_note", "")

    if not out.get("mode"):
        return out

    cfg = load()
    platforms = cfg.get("platforms")
    if not isinstance(platforms, dict) or not platforms:
        return out

    match = None
    for key in (out.get("id"), *(out.get("aliases") or ())):
        if isinstance(key, str) and key.lower() in platforms:
            match = platforms[key.lower()]
            break
    if not isinstance(match, dict):
        return out

    if "status" in match and match["status"] in VALID_STATUSES:
        out["status"] = match["status"]
        out["status_label"] = match.get("status_label") or _default_label(match["status"])
    elif match.get("status_label"):
        out["status_label"] = match["status_label"]
    if "note" in match:
        out["status_note"] = match["note"]
    return out


def announcement() -> dict | None:
    """Return the active site announcement if cached, else None."""
    ann = load().get("announcement")
    return dict(ann) if isinstance(ann, dict) else None


def latest_update() -> dict | None:
    """Return the latest published release highlight from site_config if cached, else None."""
    upd = load().get("latest_update")
    return dict(upd) if isinstance(upd, dict) else None


def mirror_base_url() -> str | None:
    """Optional live primary mirror base URL from site_config (https:// only)."""
    val = _safe_https_url(load().get("mirror_base_url"))
    if not val or "?" in val or "#" in val:
        return None
    return val.rstrip("/")


def extra_mirrors(sha256: str) -> list[str]:
    """Extra https:// mirror URLs advertised by site_config for an exact pinned sha256."""
    digest = (sha256 or "").strip().lower()
    if not _HEX64.match(digest):
        return []
    mirrors = load().get("mirrors")
    if not isinstance(mirrors, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in mirrors:
        if not isinstance(item, dict):
            continue
        if (item.get("sha256") or "").lower() != digest:
            continue
        url = _safe_https_url(item.get("url"))
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _non_neg_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _valid_showcase_slug(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip().lower()
    return text if _SLUG_RE.fullmatch(text) else None


def _valid_token(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    if not raw or len(raw) > 256 or not raw.isascii():
        return None
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in raw):
        return None
    return raw


def fetch_community_projects() -> list[dict]:
    """On-demand read of approved community decomp repositories from decompdecomp.xyz/api/projects."""
    if not projects_enabled():
        return []
    url = projects_url()
    raw = json.loads(_fetch_bytes(url).decode("utf-8", "replace"))
    items = raw.get("projects") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    for item in items[:200]:
        if not isinstance(item, dict):
            continue
        repo_url = _safe_https_url(item.get("repo_url"))
        title = str(item.get("title") or "").strip()[:120]
        if not repo_url or not title:
            continue
        pct = item.get("match_percent")
        match_percent = (
            round(float(pct), 2)
            if isinstance(pct, (int, float)) and not isinstance(pct, bool) and math.isfinite(pct)
            else None
        )
        raw_slug = str(item.get("slug") or "").strip()[:64]
        slug = raw_slug if _SAFE_CATALOG_SLUG_RE.fullmatch(raw_slug) else ""
        total_bytes = _non_neg_int(item.get("total_bytes"))
        if total_bytes is None:
            total_bytes = _non_neg_int(item.get("total_code_bytes"))
        out.append({
            "slug": slug,
            "title": title,
            "kind": "rom_save" if item.get("kind") == "rom_save" else "project",
            "platform": str(item.get("platform") or "").strip().lower()[:32],
            "platform_name": str(item.get("platform_name") or "").strip()[:60],
            "repo_url": repo_url,
            "description": str(item.get("description") or "").strip()[:280],
            "match_percent": match_percent,
            "matched_functions": _non_neg_int(item.get("matched_functions")),
            "total_functions": _non_neg_int(item.get("total_functions")),
            "matched_bytes": _non_neg_int(item.get("matched_bytes")),
            "total_bytes": total_bytes,
            "compiler": str(item.get("compiler") or "").strip()[:80],
            "rebuild_verified": bool(item.get("rebuild_verified")),
            "stars": _non_neg_int(item.get("stars")),
            "last_commit_at": str(item.get("last_commit_at") or "").strip()[:40],
            "url": _safe_https_url(item.get("url")) or "",
        })
    return out


def build_tile_map(states: list[str], max_tiles: int = 1200) -> str:
    """Compress ordered function states into at most `max_tiles` dominant letters ([maos]).

    Ties favour more progressed states (m > a > o > s). Contains zero addresses, names, or code.
    """
    if not states or max_tiles <= 0:
        return ""
    group_size = max(1, math.ceil(len(states) / max_tiles))
    tiles: list[str] = []
    for offset in range(0, len(states), group_size):
        chunk = states[offset:offset + group_size]
        counts = Counter(_TILE_CODE.get(s, "o") for s in chunk)
        tiles.append(max(_TILE_ORDER, key=lambda letter: counts[letter]))
    return "".join(tiles)


def showcase_submit_url(info: dict) -> str:
    """Build a pre-filled showcase submission link on decompdecomp.xyz with only safe query parameters."""
    params: list[tuple[str, str]] = []
    title = str(info.get("title") or "").strip()[:120]
    if title:
        params.append(("title", title))
    repo = _safe_https_url(info.get("repo") or info.get("repo_url"))
    if repo:
        params.append(("repo", repo))
    platform = str(info.get("platform") or "").strip().lower()[:32]
    if platform:
        params.append(("platform", platform))
    raw_match = info.get("match")
    if raw_match is None:
        raw_match = info.get("match_percent")
    if isinstance(raw_match, (int, float)) and not isinstance(raw_match, bool) and math.isfinite(raw_match):
        clamped = max(0.0, min(100.0, round(float(raw_match), 2)))
        params.append(("match", f"{clamped:.2f}" if clamped % 1 else f"{clamped:.1f}"))
    raw_matched = info.get("matched")
    if raw_matched is None:
        raw_matched = info.get("matched_functions")
    matched = _non_neg_int(raw_matched)
    if matched is not None:
        params.append(("matched", str(matched)))
    raw_total = info.get("total")
    if raw_total is None:
        raw_total = info.get("total_functions")
    total = _non_neg_int(raw_total)
    if total is not None:
        params.append(("total", str(total)))
    kind = info.get("kind")
    if kind in ("rom_save", "project"):
        params.append(("kind", kind))
    compiler = str(info.get("compiler") or "").strip()[:80]
    if compiler:
        params.append(("compiler", compiler))
    origin = site_origin()
    if not params:
        return f"{origin}/projects#submit"
    return f"{origin}/projects?{urllib.parse.urlencode(params)}#submit"


def _post_json_bytes(url: str, body: bytes, headers: dict[str, str], timeout: float) -> bytes:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout, context=toolchains._tls()) as resp:
        return resp.read(128 * 1024)


def _scrub_token(text: str, token: str) -> str:
    return text.replace(token, "[redacted]") if token and token in text else text


def _sanitize_publish_payload(payload: dict) -> dict:
    """Strictly allowlist outgoing showcase stats so code, paths, or symbols can never leave this machine."""
    if not isinstance(payload, dict):
        raise NetworkError("Showcase publish payload must be a JSON object.")
    pct = payload.get("match_percent")
    match_percent = (
        max(0.0, min(100.0, round(float(pct), 2)))
        if isinstance(pct, (int, float)) and not isinstance(pct, bool) and math.isfinite(pct)
        else 0.0
    )
    raw_compiler = payload.get("compiler")
    compiler = str(raw_compiler).strip()[:80] or None if isinstance(raw_compiler, str) else None
    body: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "rom_save" if payload.get("kind") == "rom_save" else "project",
        "matched_functions": _non_neg_int(payload.get("matched_functions")) or 0,
        "total_functions": _non_neg_int(payload.get("total_functions")) or 0,
        "set_aside_functions": _non_neg_int(payload.get("set_aside_functions")) or 0,
        "polished_functions": _non_neg_int(payload.get("polished_functions")) or 0,
        "matched_bytes": _non_neg_int(payload.get("matched_bytes")) or 0,
        "total_code_bytes": _non_neg_int(payload.get("total_code_bytes")) or 0,
        "match_percent": match_percent,
        "compiler": compiler,
        "rebuild_verified": bool(payload.get("rebuild_verified")),
    }
    tile_map = payload.get("tile_map")
    if isinstance(tile_map, str) and _TILE_MAP_RE.fullmatch(tile_map):
        body["tile_map"] = tile_map
    raw_models = payload.get("model_stats")
    if isinstance(raw_models, dict):
        clean_models: dict[str, int] = {}
        for key, value in raw_models.items():
            if len(clean_models) >= 12:
                break
            if not isinstance(key, str):
                continue
            name = key.strip()[:64]
            if name and isinstance(value, int) and not isinstance(value, bool) and value > 0:
                clean_models[name] = value
        if clean_models:
            body["model_stats"] = clean_models
    return body


def publish_showcase(site_slug: str, token: str, payload: dict, timeout: float = 10.0) -> dict:
    """Publish aggregate progress stats to decompdecomp.xyz with a project-scoped bearer token."""
    if not projects_enabled():
        raise NetworkError("Showcase publishing is disabled (DECOMP_SITE_CONFIG=off).")
    clean_slug = _valid_showcase_slug(site_slug)
    if not clean_slug:
        raise NetworkError("Enter a valid showcase slug (lowercase letters, digits, and hyphens, up to 64 characters).")
    clean_token = _valid_token(token)
    if not clean_token:
        raise NetworkError("Enter a valid showcase publish token.")
    origin = site_origin()
    url = _safe_https_url(f"{origin}/api/projects/{clean_slug}/publish")
    if not url:
        raise NetworkError("The configured showcase URL isn't a valid https address.")
    body = _sanitize_publish_payload(payload)
    encoded = json.dumps(body, separators=(",", ":")).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {clean_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": f"decompdecomp/{__version__} (showcase-publish)",
    }
    try:
        raw = _post_json_bytes(url, encoded, headers, timeout)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_raw = exc.read(16 * 1024).decode("utf-8", "replace")
            err_obj = json.loads(err_raw)
            if isinstance(err_obj, dict) and isinstance(err_obj.get("error"), str):
                detail = _scrub_token(err_obj["error"].strip()[:200], clean_token)
        except (OSError, ValueError):
            pass
        if exc.code in (401, 403):
            msg = "Showcase rejected the publish token (unauthorized or revoked). Check your token in Settings."
            if detail:
                msg = f"{msg} ({detail})"
            raise NetworkError(msg) from None
        if exc.code == 404:
            raise NetworkError(f"Showcase project '{clean_slug}' wasn't found. Check the showcase slug in Settings.") from None
        if exc.code == 429:
            raise NetworkError("Showcase rate limit reached. Wait a moment and try again.") from None
        if detail:
            raise NetworkError(f"Showcase rejected the update (HTTP {exc.code}): {detail}") from None
        raise NetworkError(f"Showcase server returned HTTP {exc.code}. Try again later.") from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError):
        raise NetworkError("Couldn't reach the showcase site. Check your internet connection and try again.") from None

    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError:
        raise NetworkError("Showcase returned an unreadable response. Try again later.") from None

    resp_slug = _valid_showcase_slug(data.get("slug")) or clean_slug
    resp_pct = data.get("match_percent")
    match_percent = (
        max(0.0, min(100.0, round(float(resp_pct), 2)))
        if isinstance(resp_pct, (int, float)) and not isinstance(resp_pct, bool) and math.isfinite(resp_pct)
        else body["match_percent"]
    )
    return {
        "ok": bool(data.get("ok", True)),
        "slug": resp_slug,
        "match_percent": match_percent,
        "url": _safe_https_url(data.get("url")) or f"{origin}/projects/{resp_slug}",
        "badge_url": _safe_https_url(data.get("badge_url")) or "",
        "card_url": _safe_https_url(data.get("card_url")) or "",
    }
