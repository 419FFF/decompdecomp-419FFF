"""The changing parts of a saved project's README, without replacing the owner's notes.

HTML comments mark the text we own. The local SVG travels with the save and needs no image service or game data.
When a project is explicitly linked to decompdecomp.xyz in Project Settings, the tagged visuals block also embeds
the live showcase progress card and badge alongside the local function map.
"""

import json
import math
import os
import re
import threading
import urllib.parse
from collections import Counter
from datetime import datetime, timezone
from html import escape

from ..forks.project import replace_file, write_whole
from ..network import IN_BUILD, SET_ASIDE, NetworkError
from . import site_config

CARD = "decompdecomp-progress.svg"
SUMMARY = "summary.json"
MAP_COLUMNS = 80
MAX_TILES = 4800
COLORS = {"matched": "#5ca86b", "attempt": "#e8db36", "open": "#2b2923", "aside": "#c4625e"}
FONT_SANS = 'Archivo, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif'
FONT_MONO = '"IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace'


def _compiler_name(cfg: dict) -> str | None:
    raw = cfg.get("compiler")
    if isinstance(raw, dict):
        name = str(raw.get("toolchain") or "").strip()[:80]
    elif raw:
        name = str(raw).strip()[:80]
    else:
        name = ""
    return name or None


def _rebuild_verified(cfg: dict) -> bool:
    if "rebuild_verified" in cfg:
        return bool(cfg["rebuild_verified"])
    export = cfg.get("export")
    return isinstance(export, dict) and export.get("identical") is True


def showcase_markdown(cfg: dict, title: str) -> tuple[str, str]:
    """Return (card_markdown, badge_markdown) when a valid showcase slug is configured, else ('', '')."""
    sc = cfg.get("showcase")
    slug = site_config._valid_showcase_slug(sc.get("slug")) if isinstance(sc, dict) else None
    if not slug:
        return "", ""
    origin = site_config.site_origin()
    encoded = urllib.parse.quote(slug, safe="")
    clean_title = (title or slug).replace("[", "").replace("]", "").strip() or slug
    page_url = f"{origin}/projects/{encoded}"
    card_md = f"[![{clean_title} progress]({origin}/api/card/{encoded})]({page_url})"
    badge_md = f"[![decompdecomp]({origin}/api/badge/{encoded})]({page_url})"
    return card_md, badge_md


def summary_data(net, proj, rows=None) -> tuple[dict, list[tuple[str, str]], Counter]:
    """Compute pure aggregate progress stats (zero code, symbols, game bytes, or local paths)."""
    if rows is None:
        rows = net.store.all(f"SELECT name, status, best_score, size, readable, {SET_ASIDE} AS aside FROM functions "
                             f"WHERE project_id=? AND {IN_BUILD} ORDER BY vram, unit, name", proj["id"])
    states = [(r["name"], "aside" if r["aside"] else "matched" if r["status"] == "matched" else
               "attempt" if r["best_score"] is not None else "open") for r in rows]
    counts = Counter(state for _, state in states)
    total = len(rows) - counts["aside"]
    polished = sum(1 for r in rows if not r["aside"] and r["status"] == "matched" and bool(r["readable"]))
    matched_bytes = sum(int(r["size"] or 0) for r in rows if not r["aside"] and r["status"] == "matched")
    total_code_bytes = sum(int(r["size"] or 0) for r in rows if not r["aside"])
    match_percent = round(100 * counts["matched"] / total, 2) if total else 0.0
    byte_percent = round(100 * matched_bytes / total_code_bytes, 2) if total_code_bytes else None
    cfg = net.cfg(proj)
    summary = {
        "schema_version": 1,
        "kind": "rom_save" if net.is_rom(proj) else "project",
        "platform": str(cfg.get("platform") or "").strip().lower() or None,
        "compiler": _compiler_name(cfg),
        "matched_functions": counts["matched"],
        "total_functions": total,
        "set_aside_functions": counts["aside"],
        "polished_functions": polished,
        "matched_bytes": matched_bytes,
        "total_code_bytes": total_code_bytes,
        "match_percent": match_percent,
        "byte_percent": byte_percent,
        "rebuild_verified": _rebuild_verified(cfg),
    }
    return summary, states, counts


def block(name, content, newline="\n"):
    return f"<!-- decompdecomp:{name}:start -->\n{content}\n<!-- decompdecomp:{name}:end -->".replace("\n", newline)


def _replace(text, name, content):
    newline = "\r\n" if "\r\n" in text else "\n"
    start, end = f"<!-- decompdecomp:{name}:start -->", f"<!-- decompdecomp:{name}:end -->"
    # Incomplete or duplicated markers may surround someone's notes. Leave those alone.
    if text.count(start) == text.count(end) == 1 and text.index(start) < text.index(end):
        before, rest = text.split(start, 1)
        _, after = rest.split(end, 1)
        return before + block(name, content, newline) + after
    if start in text or end in text:
        return text
    return text + (newline if text.endswith("\n") else newline * 2) + block(name, content, newline) + newline


def update(net, proj, folder, initial, best, details=None):
    """Refresh counts, summary JSON and graphics in both save modes; create the guide only on the first save."""
    summary, states, counts = summary_data(net, proj)
    total = summary["total_functions"]
    pct = 100 * counts["matched"] / total if total else 0
    progress = (f"- **Progress:** {counts['matched']} matching function(s), {best} best attempt(s)\n"
                f"- **Completion:** {counts['matched']:,} / {total:,} functions ({pct:.1f}%). "
                f"{counts['aside']:,} set aside, excluded from completion.")
    if summary["byte_percent"] is not None:
        progress += (f"\n- **Code bytes:** {summary['matched_bytes']:,} / {summary['total_code_bytes']:,} "
                     f"({summary['byte_percent']:.1f}%)")
    path = folder / "README.md"
    image = folder / CARD
    summary_path = folder / SUMMARY
    for target in (path, image, summary_path):
        # A save, a sync or an autosave writes these; a link here would write outside the progress folder.
        if target.is_symlink():
            raise NetworkError("Progress paths cannot use symbolic links. Replace the link and try again.")
        if target.exists() and target.is_dir():
            raise NetworkError("The save folder contains a path with the wrong type. Move it and try again.")
    # Preserve CRLF, Unicode, and every byte outside our blocks when adopting an existing README.
    text = path.read_bytes().decode("utf-8") if path.exists() else initial
    newline = "\r\n" if "\r\n" in text else "\n"
    if "<!-- decompdecomp:progress:" not in text:
        # Older saves and hand-written guides can contain this one known counter line. Adopt only a full
        # numeric line, never a paragraph or a line with someone's extra notes on it.
        legacy = r"(?m)^- \*\*Progress:\*\* [\d,]+ matching function(?:s|\(s\))?[,;] [\d,]+ best attempt(?:s|\(s\))?(?=\r?$)"
        text = re.sub(legacy, lambda _: block("progress", progress, newline), text, count=1)
    if details is not None and "<!-- decompdecomp:details:start -->" in text:
        text = _replace(text, "details", details)
    text = _replace(text, "progress", progress)

    cfg = net.cfg(proj)
    card_md, badge_md = showcase_markdown(cfg, proj["name"] or proj["slug"])
    if card_md:
        visuals = (
            f"## Progress\n\n{card_md}\n\n{badge_md}\n\n"
            f"### Function map\n\n![Decompilation completion and function map]({CARD})\n\n"
            "Green: matched. Yellow: attempted. Carbon: open. Red: set aside. "
            "Functions follow address, then source unit and name order.\n"
            "The card, image, and tagged counts update on save. Keep project notes outside the hidden "
            "`decompdecomp` comment pairs to preserve them."
        )
    else:
        visuals = (
            f"## Progress map\n\n![Decompilation completion and function map]({CARD})\n\n"
            "Green: matched. Yellow: attempted. Carbon: open. Red: set aside. "
            "Functions follow address, then source unit and name order.\n"
            "The image and tagged counts update on save. Keep project notes outside the hidden "
            "`decompdecomp` comment pairs to preserve them."
        )
    text = _replace(text, "visuals", visuals)
    encoded = text.encode("utf-8")
    if not path.exists() or path.read_bytes() != encoded:
        write_whole(path, text, newline="")
    svg = _card(
        states,
        counts,
        total,
        pct,
        cfg.get("platform") or "",
        title=proj["name"] or "",
        compiler=summary["compiler"],
        byte_pct=summary["byte_percent"],
        rebuild_verified=summary["rebuild_verified"],
    )
    if not image.exists() or image.read_text(encoding="utf-8") != svg:
        write_whole(image, svg)
    _write_summary(summary_path, summary)


def _write_summary(summary_path, summary: dict) -> None:
    """Write <1 KB aggregate summary.json atomically, skipping rewrites when only saved_at would change."""
    if summary_path.exists():
        try:
            existing = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and {k: v for k, v in existing.items() if k != "saved_at"} == summary:
                return
        except (OSError, ValueError):
            pass
    payload = {**summary, "saved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    encoded = json.dumps(payload, indent=2) + "\n"
    tmp = summary_path.with_name(f"{summary_path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    if tmp.is_symlink():
        raise NetworkError("Progress paths cannot use symbolic links. Replace the link and try again.")
    try:
        tmp.write_text(encoded, encoding="utf-8")
        replace_file(tmp, summary_path)
    finally:
        tmp.unlink(missing_ok=True)


def _card(states, counts, total, pct, platform="", *, title="", compiler=None, byte_pct=None, rebuild_verified=False):
    """Render the dark-carbon decompdecomp progress card and bounded function map.

    Keep all tile <g> elements as direct children of the single outer map <g> so SVG inspection tools
    and tests can count tiles via `.//{*}g/{*}g` cleanly.
    """
    group_size = max(1, math.ceil(len(states) / MAX_TILES)) if states else 1
    tiles = math.ceil(len(states) / group_size) if states else 0
    rows_count = math.ceil(tiles / MAP_COLUMNS)
    map_top = 186
    map_inner_h = max(16, rows_count * 10)
    height = map_top + map_inner_h + 26

    label = f"{counts['matched']:,} / {total:,} functions matched ({pct:.1f}%)"
    heading = (title or "Decompilation progress").strip()[:48]
    is_complete = total > 0 and counts["matched"] >= total
    pct_color = "#86d195" if is_complete else "#e8db36"
    bar_color = "#5ca86b" if is_complete else "#e8db36"
    pct_text = f"{pct:.0f}%" if pct >= 100 else f"{pct:.1f}%"

    sub_parts = [label]
    if byte_pct is not None:
        sub_parts.append(f"{byte_pct:.1f}% code")
    if compiler:
        sub_parts.append(str(compiler)[:28])
    if rebuild_verified:
        sub_parts.append("Rebuild verified")
    subtitle = " · ".join(sub_parts)

    plat_clean = str(platform or "").strip()[:24]
    plat_chip = ""
    if plat_clean:
        chip_w = max(56, int(len(plat_clean) * 7.2) + 24)
        chip_x = 820 - chip_w
        plat_chip = (
            f'<rect x="{chip_x}" y="13" width="{chip_w}" height="22" rx="4" '
            'fill="#11100d" stroke="#323029" stroke-width="1"/>'
            f'<text x="{chip_x + chip_w / 2:.1f}" y="27.5" text-anchor="middle" '
            f"font-family='{FONT_MONO}' font-size=\"11\" font-weight=\"600\" fill=\"#d8d4c6\">{escape(plat_clean)}</text>"
        )

    bar_w = max(0.0, min(792.0, 7.92 * pct))
    ticks = "".join(
        f'<line x1="{24 + 792 * f:.1f}" y1="106" x2="{24 + 792 * f:.1f}" y2="118" '
        'stroke="#11100d" stroke-opacity="0.55" stroke-width="1"/>'
        for f in (0.2, 0.4, 0.6, 0.8)
    )

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="840" height="{height}" '
        f'viewBox="0 0 840 {height}" role="img" aria-labelledby="title desc">',
        f'<title id="title">{escape(label)}</title>',
        '<desc id="desc">Completion excludes set-aside functions. Green: matched; yellow: attempted; '
        'carbon: open; red: set aside.</desc>',
        f'<rect x="0.75" y="0.75" width="838.5" height="{height - 1.5}" rx="8" '
        'fill="#1a1916" stroke="#3c3a32" stroke-width="1.5"/>',
        # Geometric dd brand mark (top-level <g>, not nested)
        '<g transform="translate(20, 17.8) scale(2.1875)">'
        '<path fill="#f2f0e6" d="M2 0h1v5H0V1h2zM1 2v2h1V2z"/>'
        '<rect fill="#e8db36" x="3.35" y="-0.7" width="4.85" height="6.4" rx="0.45"/>'
        '<path fill="#141310" d="M6 0h1v5H4V1h2zM5 2v2h1V2z"/>'
        '</g>',
        f"<text x=\"45\" y=\"28\" font-family='{FONT_SANS}' font-size=\"12.5\" font-weight=\"700\" "
        'fill="#b8b4a6">decomp<tspan fill="#f2f0e6">decomp</tspan></text>',
        plat_chip,
        '<line x1="20" y1="46" x2="820" y2="46" stroke="#2c2a24" stroke-width="1"/>',
        f"<text x=\"20\" y=\"76\" font-family='{FONT_SANS}' font-size=\"20\" font-weight=\"800\" "
        f'letter-spacing="-0.02em" fill="#f2f0e6">{escape(heading)}</text>',
        f"<text x=\"20\" y=\"95\" font-family='{FONT_MONO}' font-size=\"11.5\" fill=\"#b8b4a6\">{escape(subtitle)}</text>",
        f"<text x=\"820\" y=\"84\" text-anchor=\"end\" font-family='{FONT_SANS}' font-size=\"30\" font-weight=\"800\" "
        f'letter-spacing="-0.03em" fill="{pct_color}">{escape(pct_text)}</text>',
        '<rect x="20" y="102" width="800" height="20" rx="4" fill="#11100d" stroke="#2f2d26" stroke-width="1"/>',
        '<rect x="24" y="106" width="792" height="12" rx="2" fill="#23211b"/>',
        f'<rect x="24" y="106" width="{bar_w:.2f}" height="12" rx="2" fill="{bar_color}"/>' if bar_w > 0 else '',
        ticks,
    ]
    for index, (state, color) in enumerate(COLORS.items()):
        x = 20 + index * 196
        swatch_stroke = ' stroke="#46433a" stroke-width="1"' if state == "open" else ""
        svg.append(
            f'<rect x="{x}" y="135" width="10" height="10" rx="2" fill="{color}"{swatch_stroke}/>'
            f"<text x=\"{x + 16}\" y=\"144\" font-family='{FONT_MONO}' font-size=\"11.5\" fill=\"#b8b4a6\">"
            f'{state.title()}: <tspan fill="#f2f0e6" font-weight="600">{counts[state]:,}</tspan></text>'
        )
    svg.append(
        f"<text x=\"20\" y=\"169\" font-family='{FONT_MONO}' font-size=\"11\" fill=\"#9e9a8c\">"
        f'Function map: up to {group_size:,} function(s) per tile</text>'
    )
    svg.append(
        f'<rect x="16" y="{map_top - 6}" width="808" height="{map_inner_h + 12}" rx="4" '
        'fill="#11100d" stroke="#2c2a24" stroke-width="1"/>'
    )
    svg.append('<g>')
    for index, offset in enumerate(range(0, len(states), group_size)):
        group = states[offset:offset + group_size]
        parts = Counter(state for _, state in group)
        tile_title = group[0][0] if len(group) == 1 else f"Functions {offset + 1:,}–{offset + len(group):,}"
        svg.append(f'<g><title>{escape(tile_title)}: {escape(str(dict(parts)))}</title>')
        x, y = 20 + (index % MAP_COLUMNS) * 10, map_top + (index // MAP_COLUMNS) * 10
        for state, color in COLORS.items():
            width = 8 * parts[state] / len(group)
            if width:
                svg.append(f'<rect x="{x:.3f}" y="{y}" width="{width:.3f}" height="8" rx="1" fill="{color}"/>')
                x += width
        svg.append('</g>')
    return "\n".join([line for line in svg if line] + ['</g></svg>', ''])
