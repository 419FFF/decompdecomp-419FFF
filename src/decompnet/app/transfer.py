"""The same game on another platform: try its matched C here, as a free draft (no tokens).

app/crossref.py pairs the functions; the paired names and, by their place in paired functions, the globals are
swapped for this project's, and the C is built and judged like any draft. A wrong pair or name only costs a compile:
it can't match, and the best attempt is kept only when it beats the one before.
"""

from __future__ import annotations

import json
import logging
import re
import time

from . import crossref

log = logging.getLogger("decompdecomp")

_SYMBOL = re.compile(r"\b_?(?:func|fn|sub|D|lbl)_[0-9A-Fa-f]{6,}\w*\b")
_CALLING = re.compile(r"\b__(?:stdcall|cdecl|fastcall|thiscall|forceinline|inline)\b\s*|\b__declspec\s*\([^)]*\)\s*")
_WORD = re.compile(r"[A-Za-z_]\w*")
# a top-level line that only declares: it starts with a type (not a statement), and defines nothing
_DECLARATION = re.compile(r"(?:extern|typedef|static|struct|union|enum|unsigned|signed|const|volatile|void|int|char|"
                          r"short|long|float|double|[usf](?:8|16|32|64))\b[^={}]*;\s*(?://.*|/\*.*\*/\s*)?$")


def _plain(name: str) -> str:
    """A symbol as C spells it: a Windows program's C names have a leading underscore its source doesn't."""
    return name[1:] if name.startswith(("_func_", "_D_")) else name


def _rename(text: str, names: dict[str, str]) -> str:
    return _SYMBOL.sub(lambda m: names.get(_plain(m.group()), m.group()), text)


def _portable(text: str) -> str:
    """Spellings Visual C++ and Ghidra use that other compilers don't read."""
    text = _CALLING.sub("", text)
    text = text.replace("(...)", "()")
    text = re.sub(r"\b(?:long double|longdouble)\b", "double", text)
    text = re.sub(r"\b__int64\b", "long long", text)
    text = re.sub(r"^\s*#\s*(?:include\s*<(?:xmmintrin|intrin|windows)\.h>|pragma\s+(?:intrinsic|optimize)).*$", "",
                  text, flags=re.M)
    text = re.sub(r"\bbool\b", "int", text)
    text = re.sub(r"\btrue\b", "1", text)
    return re.sub(r"\bfalse\b", "0", text)


_STATEMENT = ("return", "goto", "else", "case", "break", "continue", "throw", "delete")
_LOCAL = re.compile(r"^[ \t]*(?:extern[ \t]+)?((?:(?:unsigned|signed|const|volatile|struct|union)[ \t]+)*[A-Za-z_]\w*)"
                    r"((?:[ \t]*\*+[ \t]*|[ \t]+)[^;={}]*);[ \t]*$", re.M)


def _definition(source: str, name: str) -> tuple[str, str]:
    """(what stands before it, the definition of `name`) of a matched source, which may hold more than one."""
    for m in re.finditer(rf"^[^\s#/][^\n;={{]*\b{re.escape(name)}\s*\([^;{{]*\)[^;{{]*\{{", source, re.M):
        depth = 0
        for at in range(m.end() - 1, len(source)):
            depth += (source[at] == "{") - (source[at] == "}")
            if depth == 0:
                return source[:m.start()], source[m.start():at + 1]
    return "", ""


def _declared_here(file_text: str) -> set[str]:
    """The project's symbols a file declares or defines at its top level."""
    return {s for line in file_text.splitlines() if line[:1] not in ("", " ", "\t", "/", "#", "}")
            for s in _SYMBOL.findall(line)}


def _split(declarators: str) -> list[str]:
    parts, depth, last = [], 0, 0
    for i, c in enumerate(declarators):
        depth += (c in "([") - (c in ")]")
        if c == "," and depth == 0:
            parts.append(declarators[last:i])
            last = i + 1
    return [*parts, declarators[last:]]


def _fit(prelude: str, code: str, taken: set[str]) -> tuple[str, str]:
    """Where this file already declares a symbol, drop the other project's declaration of it and use it through a
    cast to the type that project gave it."""
    casts: dict[str, tuple[str, str]] = {}  # symbol -> (kind, type)

    def drop(m):
        base = m.group(1)
        if base in _STATEMENT:
            return m.group()
        kept = []
        for part in _split(m.group(2)):
            d = re.match(r"\s*(\**)\s*([A-Za-z_]\w*)\s*(.*)$", part.strip(), re.S)
            if not d or d.group(2) not in taken or not _SYMBOL.fullmatch(d.group(2)):
                kept.append(part.strip())
                continue
            stars, name, rest = d.groups()
            kind = "call" if rest.startswith("(") else "array" if rest.startswith("[") else "value"
            casts.setdefault(name, (kind, base + stars))
        if len(kept) == len(_split(m.group(2))):
            return m.group()
        return f"    extern {base} {', '.join(kept)};" if kept else ""

    prelude, code = _LOCAL.sub(drop, prelude), _LOCAL.sub(drop, code)
    head, brace, body = code.partition("{")
    for name, (kind, of) in casts.items():
        if kind == "call":
            to = f"(({of} (*)()){name})("
            body = re.sub(rf"\b{name}\s*\(", lambda _, to=to: to, body)
        else:
            to = f"(({of} *)&{name})" if kind == "array" else f"(*({of} *)&{name})"
            body = re.sub(rf"\b{name}\b", lambda _, to=to: to, body)
    return prelude, head + brace + body


def _declarations(file_text: str, body: str) -> str:
    """The file's own top-level declarations of what the function names: one-line externs, prototypes and typedefs,
    and struct blocks."""
    used = set(_WORD.findall(body))
    out, block, depth = [], [], 0
    for line in file_text.splitlines():
        if depth == 0 and re.match(r"(?:typedef\s+)?(?:struct|union|enum)\b[^;(=]*(?:\{[^()]*)?$|"
                                   r"(?:typedef\s+)?(?:struct|union|enum)\b[^(=]*\{[^()]*\}[^()]*;", line):
            block, depth = [line], line.count("{") - line.count("}")
            if depth == 0 and "}" in line:
                if used & set(_WORD.findall(line)):
                    out.append(line)
                block = []
            elif depth == 0:
                depth = 1
            continue
        if depth:
            block.append(line)
            depth += line.count("{") - line.count("}")
            if depth <= 0 and ";" in line:
                if used & set(_WORD.findall(" ".join(block[:1] + block[-1:]))):
                    out += block
                block, depth = [], 0
            continue
        if not _DECLARATION.match(line) or line in out:
            continue
        named = set(_WORD.findall(line)) - {"extern", "int", "char", "void", "float", "double", "unsigned", "short",
                                            "long", "const", "struct", "static", "typedef", "signed"}
        if named & used:
            out.append(line)
    return "\n".join(out)


def drafts(engine, proj, fn) -> list[tuple[str, str]]:
    """(prelude, definition) pairs to try for fn, from each platform that has its function matched."""
    net = engine.net
    try:
        platform = crossref._platform(proj)
        if platform not in crossref._EXTRACT or fn["status"] == "matched":
            return []
        found = sorted(crossref.references(net, proj).get(fn["name"], ()), key=lambda r: not r[2])
        out = []
        for other_id, name, _strong in found:
            other = net.store.one("SELECT * FROM projects WHERE id=?", other_id)
            row = net.store.one("SELECT * FROM functions WHERE project_id=? AND name=? AND status='matched'",
                                other_id, name)
            if other is None or row is None:
                continue
            source, whole = row["matched_source"], ""
            if net.fork_slug(other["slug"]):
                _, fp, _ = engine.get(other["slug"])
                source = engine._current_source(fp, row) or source
                unit = fp.unit(row["unit"])
                if unit.source and (fp.root / unit.source).is_file():
                    whole = (fp.root / unit.source).read_text(errors="replace", encoding="utf-8")
            if not source:
                continue
            names = dict(crossref.names(net, proj, other_id))
            mine = json.loads(fn["meta"] or "{}").get("symbol") or fn["name"]
            theirs = json.loads(row["meta"] or "{}").get("symbol") or row["name"]
            names[_plain(theirs)] = mine
            before, body = _definition(source, _plain(theirs))
            if not body:
                continue
            code = _portable(_rename(body, names))
            declared = _declarations(whole or before, body)
            if whole and before.strip():
                declared = "\n".join(filter(None, (declared, _declarations(before, body))))
            declared = _portable(_rename(declared, names))
            here = None
            if net.fork_slug(proj["slug"]):  # (a ROM project's function is judged by itself: nothing to clash with)
                fp = engine.get(proj["slug"])[1]
                unit = fp.unit(fn["unit"])
                here = fp.root / unit.source if unit.source else None
            taken = _declared_here(here.read_text(errors="replace", encoding="utf-8")) if here and here.is_file() else set()
            declared, code = _fit(declared, code, taken)
            if platform in ("gc", "wii", "nds"):  # CodeWarrior reads C89 unless told: declarations among statements
                out.append((declared, f"#pragma c99 on\n{code}\n#pragma c99 reset"))  # this definition only
            if declared.strip():
                out.append((declared, code))
            out.append(("", code))
        return out
    except Exception:  # a draft is a help, never a reason anything else fails
        log.exception("cross-platform draft for %s failed", fn["name"])
        return []


def candidates(net, proj) -> list:
    """The open functions with a matched counterpart on another platform, the surest pairs and smallest first."""
    refs = crossref.references(net, proj)
    rows = net.store.all("SELECT * FROM functions WHERE project_id=? AND status='open'", proj["id"])
    out = []
    for fn in rows:
        sure = [r[2] for r in refs.get(fn["name"], ())
                if net.store.one("SELECT 1 FROM functions WHERE project_id=? AND name=? AND status='matched'", r[0], r[1])]
        if sure:
            out.append((not any(sure), fn["n_insns"], fn["id"], fn))
    return [c[3] for c in sorted(out, key=lambda c: c[:3])]


# ------------------------------------------------------------------------- look-alikes in the same project

ALIKE = 0.8             # how like (app's find_similar) a matched function must be for its C to be tried
REFS_FOR = 30 * 60      # a project's calls and globals are read again after this long
_refs: dict[tuple[int, int], tuple[float, dict]] = {}


def alike(engine, proj, fn, matched: bool, top: int = 3) -> list:
    """(row, similarity) of the functions like fn that are matched (matched=True) or still open."""
    net = engine.net
    if net.fork_slug(proj["slug"]):
        found = engine.similar(proj, engine.get(proj["slug"])[1], fn, top=top)
    else:
        found = net.similar(proj, fn, top=top)
    return [(r, sim) for r, sim in found if sim >= ALIKE and (r["status"] == "matched") == matched
            and (matched or r["status"] == "open")]


def _references(net, proj) -> dict:
    """name -> (what it calls, the globals it names), in order, where the platform's code can be read."""
    key = (id(net), proj["id"])
    at, found = _refs.get(key, (0.0, {}))
    if time.time() - at > REFS_FOR:
        found = {}
        if crossref._platform(proj) in crossref._EXTRACT:
            try:
                found = {n: (v[2], v[3]) for n, v in crossref._functions(net, proj).items()}
            except Exception:  # without them only the function's own name is swapped
                log.exception("look-alikes: %s's code can't be read", proj["slug"])
        _refs[key] = (time.time(), found)
    return found


def lookalikes(engine, proj, fn) -> list[tuple[str, str]]:
    """(prelude, definition) pairs from the matched functions that look like fn: their C with its names swapped for
    fn's (its own, and the calls and globals that stand in the same places)."""
    net = engine.net
    try:
        if fn["status"] == "matched":
            return []
        out = []
        mine = json.loads(fn["meta"] or "{}").get("symbol") or fn["name"]
        for row, _sim in alike(engine, proj, fn, matched=True)[:2]:
            row = net.store.one("SELECT * FROM functions WHERE id=?", row["id"])
            source, whole = row["matched_source"], ""
            fp = engine.get(proj["slug"])[1] if net.fork_slug(proj["slug"]) else None
            if fp is not None:
                source = engine._current_source(fp, row) or source
                unit = fp.unit(row["unit"])
                if unit.source and (fp.root / unit.source).is_file():
                    whole = (fp.root / unit.source).read_text(errors="replace", encoding="utf-8")
            if not source:
                continue
            theirs = json.loads(row["meta"] or "{}").get("symbol") or row["name"]
            before, body = _definition(source, _plain(theirs))
            if not body:  # (a ROM match's source may spell it by its plain name)
                continue
            refs = _references(net, proj)
            names = {}
            here, there = refs.get(fn["name"]), refs.get(row["name"])
            if here and there:
                for a, b in zip(there, here):
                    if len(a) == len(b):
                        names.update({_plain(x): y for x, y in zip(a, b)})
            names[_plain(theirs)] = mine
            code = _rename(body, names)
            declared = _rename("\n".join(filter(None, (_declarations(whole or before, body),
                                                       _declarations(before, body) if whole else ""))), names)
            taken = set()
            if fp is not None:
                unit = fp.unit(fn["unit"])
                if unit.source and (fp.root / unit.source).is_file():
                    taken = _declared_here((fp.root / unit.source).read_text(errors="replace", encoding="utf-8"))
            declared, code = _fit(declared, code, taken)
            if declared.strip():
                out.append((declared, code))
            out.append(("", code))
        return out
    except Exception:  # a draft is a help, never a reason anything else fails
        log.exception("look-alike draft for %s failed", fn["name"])
        return []
