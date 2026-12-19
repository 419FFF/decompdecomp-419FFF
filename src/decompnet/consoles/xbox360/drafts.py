"""Machine drafts for autopilot: Ghidra's decompiler over the program's raw code.

Ghidra can't open the PowerPC COFF objects the units are, so the whole program's functions are decompiled once from
the raw code of the program jeff took out of the XEX, and cached; a draft then costs nothing. compilable() turns one
into C++ that compiles beside the project's common.h. The first try on Minecraft: 62 of 200 small functions matched
from the draft alone, most of them the smallest ones.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

from ...forks import ghidra
from ...forks.project import STATE
from ...hostenv import NO_WINDOW

LARGEST = 1024  # bytes: a bigger function's draft practically never matches, and takes Ghidra longest
TIMEOUT = 3600
SCRIPTS = Path(__file__).parent / "ghidra_scripts"
_lock = threading.Lock()
_cache: dict[Path, dict[str, str]] = {}
PRELUDE = """typedef unsigned char undefined, undefined1, byte, uchar;
typedef unsigned short undefined2, ushort;
typedef unsigned int undefined4, uint, dword;
typedef unsigned __int64 undefined8, ulonglong, qword;
typedef __int64 longlong;
typedef void code;
#define ZEXT48(x) ((ulonglong)(uint)(x))
#define SEXT48(x) ((longlong)(int)(x))
#define ZEXT18(x) ((ulonglong)(byte)(x))
#define ZEXT28(x) ((ulonglong)(ushort)(x))"""
# the type in Ghidra's name for a global it has no symbol for (uRam82c6c43c: an unsigned int there)
RAM_TYPES = {"b": "byte", "c": "char", "s": "short", "u": "uint", "i": "int", "l": "longlong", "f": "float",
             "d": "double"}


def _code(exe: bytes) -> tuple[int, bytes]:
    """(address, bytes) of the program's .text."""
    lfanew, = struct.unpack_from("<I", exe, 0x3C)
    count, = struct.unpack_from("<H", exe, lfanew + 6)
    optional, = struct.unpack_from("<H", exe, lfanew + 20)
    base, = struct.unpack_from("<I", exe, lfanew + 24 + 28)
    for i in range(count):
        at = lfanew + 24 + optional + 40 * i
        if exe[at:at + 8].rstrip(b"\0") == b".text":
            size, rva, _, raw = struct.unpack_from("<IIII", exe, at + 8)
            return base + rva, exe[raw:raw + size]
    raise ValueError("the program has no .text section")


def _decompile(root: Path, exe: bytes, functions: list[tuple[str, str]], out: Path) -> dict[str, str]:
    address, code = _code(exe)
    with tempfile.TemporaryDirectory(prefix="decomp-x360-ghidra-") as tmp:
        work = Path(tmp)
        (work / "text.bin").write_bytes(code)
        (work / "list.txt").write_text("".join(f"{name} {at}\n" for name, at in functions), encoding="utf-8")
        argv = [str(ghidra._headless()), tmp, "p", "-import", str(work / "text.bin"), "-loader", "BinaryLoader",
                "-loader-baseAddr", f"{address:x}", "-processor", "PowerPC:BE:64:64-32addr", "-noanalysis",
                "-scriptPath", str(SCRIPTS), "-postScript", "Draft360.java", str(work / "list.txt"),
                str(work / "out.c"), "-deleteProject"]
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", env=ghidra._env(),
                              stdin=subprocess.DEVNULL, timeout=TIMEOUT, creationflags=NO_WINDOW)
        if not (work / "out.c").exists():
            raise OSError(f"Ghidra made no drafts: {(done.stdout + done.stderr)[-800:]}")
        text = (work / "out.c").read_text(encoding="utf-8", errors="replace")
    found = dict(re.findall(r"(?ms)^//=== (\S+)\n(.*?)(?=^//=== |\Z)", text))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(found), encoding="utf-8")
    return found


def drafts(root: Path) -> dict[str, str]:
    """name -> Ghidra's C for every function up to LARGEST bytes; {} when Ghidra can't be run."""
    exe_path = next((root / "orig").glob("*.exe"), None)
    if exe_path is None or not ghidra.available():
        return {}
    with _lock:
        cache_dir = root / STATE / "ghidra"
        symbols = (root / "symbols.txt").read_text(encoding="utf-8")
        functions = [(m[1], m[2]) for m in re.finditer(
            r"(?m)^(\S+) = \.text:0x([0-9A-F]+); // type:function size:0x([0-9A-F]+)", symbols)
            if 0 < int(m[3], 16) <= LARGEST]
        exe = exe_path.read_bytes()
        key = hashlib.sha1(exe + repr(functions).encode()).hexdigest()[:16]
        path = cache_dir / f"program-{key}.json"
        if path not in _cache:
            try:
                if path.exists():
                    _cache[path] = json.loads(path.read_text(encoding="utf-8"))
                else:
                    logging.getLogger("decompdecomp").info("Ghidra is drafting %d Xbox 360 functions", len(functions))
                    _cache[path] = _decompile(root, exe, functions, path)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                logging.getLogger("decompdecomp").exception("drafting the Xbox 360 program failed")
                return {}
        return _cache[path]


def compilable(name: str, draft: str, known: str = "") -> tuple[str, str] | None:
    """(prelude, definition) of a draft as C++: functions and data named as the program's symbols are, what it uses
    declared (unless `known`, the headers and the unit's file, already does)."""
    text = re.sub(r"/\*.*?\*/", "", draft, flags=re.S).strip()
    text = re.sub(r"\b(?:func_0x|FUN_)([0-9a-f]{8})", lambda m: "fn_" + m[1].upper(), text)
    text = re.sub(r"\b(?:_?DAT|UNK|PTR_DAT|PTR_FUN|PTR|FLOAT|DOUBLE)_([0-9a-f]{8})", lambda m: "lbl_" + m[1].upper(), text)
    ram: dict[str, str] = {}  # lbl_ name -> C type

    def global_name(m) -> str:
        pointers, letter, label = m[1].count("p"), m[2], "lbl_" + m[3].upper()
        ram[label] = RAM_TYPES.get(letter, "uint") + " " + "*" * pointers
        return label

    text = re.sub(r"\b(p*)([a-z])Ram([0-9a-f]{8})\b", global_name, text)
    head = text.split("{", 1)[0]
    if "{" not in text:
        return None
    if not re.search(rf"\b{re.escape(name)}\b", head):
        head, swapped = re.subn(r"\bfn_[0-9A-F]{8}\b", name, head, count=1)
        if not swapped:
            return None
        text = head + "{" + text.split("{", 1)[1]
    calls = sorted(set(re.findall(r"\b(fn_[0-9A-F]{8})\s*\(", text)) - {name})
    data = sorted(set(re.findall(r"\b(lbl_[0-9A-F]{8})\b", text)))
    declared = [f'extern "C" int {f}(...);' for f in calls if not re.search(rf"\b{f}\s*\([^;{{]*\)\s*[;{{]", known)]
    declared += [f'extern "C" {ram.get(d, "int ")}{d};' for d in data if not re.search(rf"\b{d}\b\s*;", known)]
    return "\n".join([PRELUDE, *declared]), 'extern "C" ' + text + "\n"
