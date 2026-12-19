"""A project from the user's default.xex: what its header says, then project_template/ and its first build."""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import sys
from pathlib import Path

from ... import toolchains
from ...forks.project import ForkError, ForkProject
from . import container, xexpatch

TEMPLATE = Path(__file__).parent / "project_template"
# the compiler builds there is a compiler for, by the build number the program records for c2
COMPILERS = {11886: "X360/16.00.11886.00", 2110: "X360/14.00.2110"}
COMMON_H = """#pragma once
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned __int64 u64;
typedef signed char s8;
typedef short s16;
typedef int s32;
typedef __int64 s64;
typedef float f32;
typedef double f64;
/* a member at an offset, until the class is known */
#define AT(type, base, offset) (*(type *)((char *)(base) + (offset)))
"""


def load(path: Path, title_update: str = "") -> tuple[bytes, str]:
    """The program a project is made from (patched with the title update, when one is given) and the game's title."""
    data, title = container.program(path)
    if title_update := title_update.strip().strip('"'):
        try:
            data = xexpatch.apply(data, container.patch(Path(title_update).expanduser()))
        except AssertionError as e:
            raise ForkError(f"the title update couldn't be applied: {e or 'it is not one this program can take'}") from None
    return data, title


def game_info(path: Path, title_update: str = "") -> dict:
    data, title = load(path, title_update)
    return info_of(data, title)


def info_of(data: bytes, title: str) -> dict:
    count, = struct.unpack_from(">I", data, 20)
    options = dict(struct.unpack_from(">II", data, 24 + 8 * i) for i in range(count))
    title_id = struct.unpack_from(">I", data, options[0x40006] + 12)[0] if 0x40006 in options else 0
    build = None
    if at := options.get(0x200FF):
        size, = struct.unpack_from(">I", data, at)
        for i in range(at + 4, at + size, 16):
            if data[i:i + 8].rstrip(b"\0") == b"C2":
                build = struct.unpack_from(">H", data, i + 12)[0]
    sha1 = hashlib.sha1(data).hexdigest()
    return {"platform": "xbox360", "id": f"{title_id:08X}-{sha1[:8]}", "title": title or f"Xbox 360 game {title_id:08X}",
            "sha1": sha1, "compiler": COMPILERS.get(build), "build": build}


def own_compilers() -> Path:
    """Where the user can put compilers from a development kit they own: <build>/cl.exe (with its DLLs beside it),
    <build> being the number the game records (its compiler's, or else its kit's)."""
    return toolchains.root() / "x360-own"


def kit_build(data: bytes) -> int | None:
    """The development kit's build number (XAPILIB's), for a program that records no compiler."""
    count, = struct.unpack_from(">I", data, 20)
    at = dict(struct.unpack_from(">II", data, 24 + 8 * i) for i in range(count)).get(0x200FF)
    if not at:
        return None
    size, = struct.unpack_from(">I", data, at)
    return next((struct.unpack_from(">H", data, i + 12)[0] for i in range(at + 4, at + size, 16)
                 if data[i:i + 8].rstrip(b"\0") == b"XAPILIB"), None)


def own_compiler(build: int | None) -> str | None:
    cl = own_compilers() / str(build) / "cl.exe"
    return str(cl.parent) if build and cl.is_file() else None


def tool_args() -> list[str]:
    jeff = toolchains.ensure("jeff", log=lambda *_: None)
    packs = toolchains.ensure("mwcc", log=lambda *_: None)
    return ["--jeff", str(jeff / "jeff.exe"), "--compilers", str(packs)]


def create(root: Path, game: Path, *, compiler: str | None = None, log=print, title_update: str = "") -> dict:
    if title_update.strip():
        log("applying the title update")
    data, title = load(game, title_update)
    info = info_of(data, title)
    wanted = info["build"] or kit_build(data)
    compiler = compiler or info["compiler"] or own_compiler(wanted)  # (a folder of the user's own: a full path)
    if not compiler:
        used = f"Visual C++ build {info['build']}" if info["build"] else "a development kit that records no compiler version"
        raise ForkError(f"this game was built with {used}: there is no matching Xbox 360 compiler for it here. If you own that "
                        f"development kit, put its compiler (cl.exe and the DLLs beside it) in {own_compilers() / str(wanted)}")
    toolchains.ensure("jeff", log=log)
    toolchains.ensure("mwcc", log=log)
    shutil.copytree(TEMPLATE, root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    (root / "orig").mkdir(parents=True, exist_ok=True)
    (root / "orig" / "default.xex").write_bytes(data)
    (root / "include").mkdir(exist_ok=True)
    (root / "include" / "common.h").write_text(COMMON_H, encoding="utf-8", newline="\n")
    (root / ".gitignore").write_text("orig/\nbuild/\n.decomp-wtf/\n", encoding="utf-8")
    args = [compiler, *tool_args()]  # (positional: the app replaces everything from the first -- on)
    fp = ForkProject(root)
    log(f"splitting {info['title']} with jeff and writing its build")
    for cmd in (["python", "tools/configure.py", *args], ["ninja", "all_source"]):
        ok, tail = fp.run([sys.executable if c == "python" else c for c in cmd], log=log, platform="xbox360")
        if not ok:
            raise ForkError(f"setting the project up failed: {cmd[0]}\n{tail[-1500:]}")
    (root / ".decomp.wtf.json").write_text(json.dumps({
        "created": "from scratch", "platform": "xbox360", "version": info["id"], "compiler": compiler,
        "game": {"what": "your copy of the game's default.xex", "path": "orig/default.xex",
                 "sha1": info["sha1"]},
        "setup": [["python", "tools/configure.py", compiler, *tool_args()], ["ninja", "all_source"]],
    }, indent=2), encoding="utf-8")
    return {"platform": "xbox360", "id": info["id"], "title": info["title"], "compiler": compiler}
