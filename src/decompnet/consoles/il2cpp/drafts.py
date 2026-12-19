"""Machine drafts for autopilot: Ghidra's decompiler over the game's functions, all at once, cached; a draft then costs
nothing. compilable() turns one into C++ naming what the target names."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from ...forks import ghidra
from ...forks.project import STATE
from ...hostenv import NO_WINDOW
from . import split

BASE = 0x180000000
LARGEST = 768  # bytes
TIMEOUT = 3600
SCRIPT = Path(__file__).parent.parent / "xbox360" / "ghidra_scripts"  # Draft360.java: decompiles a list of addresses
_lock = threading.Lock()
_cache: dict[Path, tuple[dict, dict, set]] = {}
PRELUDE = """typedef unsigned char undefined, undefined1, byte, uchar;
typedef unsigned short undefined2, ushort;
typedef unsigned int undefined4, uint, dword;
typedef unsigned __int64 undefined8, ulonglong, qword;
typedef __int64 longlong;
typedef longlong code(...);
#define ZEXT48(x) ((ulonglong)(uint)(x))
#define ZEXT18(x) ((ulonglong)(byte)(x))
#define ZEXT28(x) ((ulonglong)(ushort)(x))
#define SEXT48(x) ((longlong)(int)(x))"""
SIZED = {"1": "undefined1", "2": "undefined2", "4": "undefined4", "8": "undefined8"}


def _load(root: Path):
    """(name -> Ghidra's C, address -> symbol name, addresses of functions that never return)."""
    dll, dump = root / "orig" / "GameAssembly.dll", root / "orig" / "dump" / "dump.cs"
    if not dll.is_file() or not dump.is_file() or not ghidra.available():
        return {}, {}, set()
    with _lock:
        cache = root / STATE / "ghidra" / f"program-{hashlib.sha1(dump.read_bytes()).hexdigest()[:16]}.json"
        if cache not in _cache:
            every, game, _ = split.read_dump(dump)
            program = split.Program(dll)
            splitter = split.Splitter(program, every, game)
            wanted = [(game[r][1], r) for r in sorted(game) if 0 < splitter.size(r) <= LARGEST]
            noreturn = set()
            for _, rva in wanted:  # a call with int3 after it never comes back
                for ins in splitter.md.disasm(program.bytes(rva, splitter.size(rva) + 1), rva):
                    if ins.mnemonic == "call" and ins.op_str.startswith("0x") \
                            and program.bytes(ins.address + ins.size, 1) == b"\xcc":
                        noreturn.add(int(ins.op_str, 16))
            try:
                drafts = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else _decompile(program, wanted, cache)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                logging.getLogger("decompdecomp").exception("drafting the IL2CPP game failed")
                return {}, {}, set()
            _cache[cache] = (drafts, every, noreturn)
        return _cache[cache]


def _decompile(program, wanted, cache: Path) -> dict[str, str]:
    logging.getLogger("decompdecomp").info("Ghidra is drafting %d IL2CPP functions", len(wanted))
    low = min(s[1] for s in program.sections if s[0] in (".text", "il2cpp"))
    high = max(s[1] + s[2] for s in program.sections if s[0] in (".text", "il2cpp"))
    image = bytearray(high - low)  # both code sections where they sit, so calls between them resolve
    for name, rva, size, raw, raw_size in program.sections:
        if name in (".text", "il2cpp"):
            data = program.d[raw:raw + min(size, raw_size)]
            image[rva - low:rva - low + len(data)] = data
    with tempfile.TemporaryDirectory(prefix="decomp-il2cpp-ghidra-") as tmp:
        work = Path(tmp)
        (work / "code.bin").write_bytes(image)
        (work / "list.txt").write_text("".join(f"{name} {BASE + rva:X}\n" for name, rva in wanted), encoding="utf-8")
        argv = [str(ghidra._headless()), tmp, "p", "-import", str(work / "code.bin"), "-loader", "BinaryLoader",
                "-loader-baseAddr", f"{BASE + low:x}", "-processor", "x86:LE:64:default", "-cspec", "windows",
                "-noanalysis", "-scriptPath", str(SCRIPT), "-postScript", "Draft360.java", str(work / "list.txt"),
                str(work / "out.c"), "-deleteProject"]
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", env=ghidra._env(),
                              stdin=subprocess.DEVNULL, timeout=TIMEOUT, creationflags=NO_WINDOW)
        if not (work / "out.c").exists():
            raise OSError(f"Ghidra made no drafts: {(done.stdout + done.stderr)[-800:]}")
        text = (work / "out.c").read_text(encoding="utf-8", errors="replace")
    found = dict(re.findall(r"(?ms)^//=== (\S+)\n(.*?)(?=^//=== |\Z)", text))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(found), encoding="utf-8")
    return found


def drafts(root: Path) -> dict[str, str]:
    return _load(root)[0]


def compilable(root: Path, name: str, draft: str, known: str = "") -> tuple[str, str] | None:
    """(prelude, definition) of a draft as C++."""
    _, every, noreturn = _load(root)
    by_name = {label: rva for rva, label in every.items()}
    text = re.sub(r"/\*.*?\*/", "", draft, flags=re.S).strip()
    # what Ghidra writes for the int3 after a call that doesn't return
    text = re.sub(r"\n\s*(?:\w+ = )?\(code \*\)swi\(3\);\s*\n\s*(?:\w+ = )?\(\*\w+\)\(\);(?:\s*\n\s*return[^;]*;)?", "", text)
    text = re.sub(r"\n\s*\w+\s*\*?\w*pcVar\d+;", "", text)
    called, data = {}, {}
    text = re.sub(r"\n\s*(?:UN)?LOCK\(\);", "", text)
    text = re.sub(r"\b([A-Za-z_]\w*)\._(\d+)_(\d)_",  # part of a wider variable
                  lambda m: f"(*({SIZED.get(m[3], 'undefined4')} *)((char *)&{m[1]} + {m[2]}))", text)

    def function(m) -> str:
        rva = int(m[1], 16) - BASE
        label = every.get(rva, f"f_{rva:X}")
        called[label] = rva in noreturn
        return label

    def global_(m) -> str:
        label = f"d_{int(m[2], 16) - BASE:X}"
        data[label] = {"c": "char", "s": "short", "i": "int", "u": "uint", "l": "longlong", "f": "float",
                       "b": "byte"}.get(m[1][-1:], "longlong")
        return label

    text = re.sub(r"\b(?:func_0x|FUN_)0*([0-9a-f]{9})", function, text)
    for label in re.findall(r"\b(\w+__\w*_[0-9A-F]{4,8})\s*\(", text):  # named functions it calls
        if label in by_name:
            called[label] = by_name[label] in noreturn
    text = re.sub(r"\b(p*[a-z]Ram)0*([0-9a-f]{9})\b", global_, text)
    text = re.sub(r"\b(_?DAT|UNK|PTR_DAT|PTR)_0*([0-9a-f]{9})\b", global_, text)
    for label in data:  # a flag compared with a character is one byte
        if re.search(rf"\b{label}\s*[=!]=\s*'", text) or re.search(rf"\b{label}\s*=\s*(?:'|true|false)", text):
            data[label] = "char"
    if "{" not in text:
        return None
    for label in data:  # called through, or followed as a pointer
        if re.search(rf"\(\*{label}\)\s*\(|{label}\s*[=!]=\s*\(code \*\)", text):
            data[label] = "code *"
        elif re.search(rf"(?<![\w\)\]] )\*{label}\b|\b{label}\[", text):
            data[label] = "longlong *"
    head, body = text.split("{", 1)
    if not re.search(rf"\b{re.escape(name)}\b", head):
        return None
    declared = []
    for label, never in sorted(called.items()):
        if label != name and not re.search(rf"\b{label}\s*\([^;{{]*\)\s*[;{{]", known):
            declared.append(f'extern "C" {"__declspec(noreturn) void" if never else "longlong"} {label}(...);')
    declared += [f'extern "C" {kind} {label};' for label, kind in sorted(data.items())
                 if not re.search(rf"\b{label}\b\s*;", known)]
    for high, low in sorted(set(re.findall(r"\bCONCAT(\d)(\d)\b", text))):
        if int(high) + int(low) <= 8:
            declared.insert(0, f"#define CONCAT{high}{low}(a, b) (((ulonglong)(a) << {int(low) * 8}) | ((ulonglong)(b) & "
                               f"{hex((1 << int(low) * 8) - 1)}))")
    return "\n".join([PRELUDE, *declared]), 'extern "C" ' + head + "{" + body + "\n"
