"""A project from the user's own Unity IL2CPP game (its GameAssembly.dll, with the game's data folder beside it)."""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

from ... import msvc_needed, toolchains
from ...forks.project import ForkError, ForkProject
from ...hostenv import NO_WINDOW
from . import split

TEMPLATE = Path(__file__).parent / "project_template"
COMMON_H = """#pragma once
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned __int64 u64;
typedef void Obj;
/* a member at an offset, until the class is declared */
#define AT(type, base, offset) (*(type *)((char *)(base) + (offset)))
"""


def metadata_of(dll: Path) -> Path | None:
    return next(dll.parent.glob("*_Data/il2cpp_data/Metadata/global-metadata.dat"), None)


def is_il2cpp(path: Path) -> bool:
    """A 64-bit Windows library with IL2CPP's own code section."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        pe, = struct.unpack_from("<I", head, 0x3C)
        count, opt = struct.unpack_from("<H", head, pe + 6)[0], struct.unpack_from("<H", head, pe + 20)[0]
        names = {head[a:a + 8].rstrip(b"\0") for a in (pe + 24 + opt + 40 * i for i in range(count))}
        return head[:2] == b"MZ" and struct.unpack_from("<H", head, pe + 4)[0] == 0x8664 and b"il2cpp" in names
    except (OSError, struct.error):
        return False


def game_info(path: Path) -> dict:
    path = Path(path)
    if not is_il2cpp(path):
        raise ForkError("that isn't a 64-bit IL2CPP game library (GameAssembly.dll)")
    if metadata_of(path) is None:
        raise ForkError("global-metadata.dat isn't beside it: pick GameAssembly.dll where the game is installed, with "
                        "its _Data folder next to it")
    sha1 = hashlib.sha1(path.read_bytes()).hexdigest()
    data = next(path.parent.glob("*_Data"))
    return {"platform": "il2cpp", "id": sha1[:8], "title": data.name.removesuffix("_Data"), "sha1": sha1}


def dumper() -> Path:
    exe = toolchains.root() / "il2cppdumper" / "Il2CppDumper.exe"
    if not exe.is_file():
        raise ForkError(f"Il2CppDumper isn't there: put it (github.com/Perfare/Il2CppDumper) in {exe.parent}")
    return exe


def compiler_for(dll: Path) -> dict:
    found = msvc_needed.describe(msvc_needed.rich_build(dll.read_bytes()[:4096]) or 0)
    if not found["toolset"]:
        raise ForkError("the game doesn't say which Visual C++ built it")
    if not found["installed"]:
        raise ForkError(f"this game was built with Visual C++ {found['toolset']} (build {found['build']}), which isn't "
                        "installed: use \"Install it\" on the import screen, then import again")
    return found


def create(root: Path, game: Path, *, log=print) -> dict:
    info = game_info(game)
    compiler = compiler_for(game)
    if not compiler["exact"]:
        log(f"note: the game used build {compiler['build']}; the installed {compiler['toolset']} is build "
            f"{compiler['installed_build']}")
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(TEMPLATE, root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    (root / "orig").mkdir(exist_ok=True)
    shutil.copyfile(game, root / "orig" / "GameAssembly.dll")
    dump = root / "orig" / "dump"
    dump.mkdir(exist_ok=True)
    log("reading the game's classes and methods with Il2CppDumper")
    subprocess.run([str(dumper()), str(game), str(metadata_of(game)), str(dump)], stdin=subprocess.DEVNULL,
                   capture_output=True, timeout=900, creationflags=NO_WINDOW)  # (it ends by waiting for a key, and fails)
    if not (dump / "dump.cs").is_file():
        raise ForkError("Il2CppDumper made no outline of this game (its metadata may be encrypted or too new)")
    log("cutting the game's own functions out of the program")
    count = split.split(root / "orig" / "GameAssembly.dll", dump / "dump.cs", root)
    log(f"{count} functions of the game's own code")
    (root / "include").mkdir(exist_ok=True)
    (root / "include" / "common.h").write_text(COMMON_H, encoding="utf-8", newline="\n")
    (root / ".gitignore").write_text("orig/\nbuild/\n.decomp-wtf/\n", encoding="utf-8")
    args = [compiler["installed"]]
    fp = ForkProject(root)
    for cmd in ([sys.executable, "tools/configure.py", *args], ["ninja", "all_source"]):
        ok, tail = fp.run(cmd, log=log, platform="il2cpp")
        if not ok:
            raise ForkError(f"setting the project up failed: {cmd[-1]}\n{tail[-1500:]}")
    (root / ".decomp.wtf.json").write_text(json.dumps({
        "created": "from scratch", "platform": "il2cpp", "version": info["id"], "compiler": f"MSVC {compiler['toolset']}",
        "game": {"what": "your copy of the game's GameAssembly.dll", "path": "orig/GameAssembly.dll", "sha1": info["sha1"]},
        "setup": [["python", "tools/configure.py", *args], ["ninja", "all_source"]],
    }, indent=2), encoding="utf-8")
    return {"platform": "il2cpp", "id": info["id"], "title": info["title"], "compiler": f"MSVC {compiler['toolset']}"}
