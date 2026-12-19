"""Which Visual C++ built a Windows program, whether this computer has it, and installing it (Windows).

The program says: its Rich header counts the objects each compiler build made, and the build that made most of them is
the one the game's code was built with. A Unity version doesn't say (IL2CPP code is built with whatever the
developer's computer had: a Unity 2020 game here was built with a 2024 compiler).

Visual Studio's installer offers one patch of each toolset (the latest), so a game's exact build may not be on offer:
`exact` says whether the installed one is the same build.
"""

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
from pathlib import Path

from .hostenv import NO_WINDOW

# first compiler build of each toolset (cl 19.xx.<build>): Visual C++ 14.29 (2019 16.11) to 14.50 (2026)
TOOLSETS = ((30133, "14.29"), (30705, "14.30"), (31104, "14.31"), (31326, "14.32"), (31629, "14.33"),
            (31933, "14.34"), (32215, "14.35"), (32532, "14.36"), (32822, "14.37"), (33130, "14.38"),
            (33519, "14.39"), (33807, "14.40"), (34120, "14.41"), (34433, "14.42"), (34808, "14.43"),
            (35207, "14.44"), (35500, "14.50"), (36000, "14.51"))
CODE_PRODUCTS = (260, 261)  # the Rich header's ids for C and C++ objects of 2015 and newer


def rich_build(head: bytes) -> int | None:
    """The compiler build that made most of a program's C and C++ objects, from the start of its file."""
    if head[:2] != b"MZ" or len(head) < 0x40:
        return None
    pe, = struct.unpack_from("<I", head, 0x3C)
    at = head.find(b"Rich", 0x40, pe)
    if at < 0:
        return None
    key, = struct.unpack_from("<I", head, at + 4)
    words = []
    for p in range(at - 4, 0x3C, -4):
        word = struct.unpack_from("<I", head, p)[0] ^ key
        if word == 0x536E6144:  # "DanS": where the list starts
            break
        words.append(word)
    words = words[::-1][3:]
    counts: dict[int, int] = {}
    for i in range(0, len(words) - 1, 2):
        if words[i] >> 16 in CODE_PRODUCTS:
            counts[words[i] & 0xFFFF] = counts.get(words[i] & 0xFFFF, 0) + words[i + 1]
    return max(counts, key=counts.get) if counts else None


def toolset(build: int) -> str | None:
    return next((name for first, name in reversed(TOOLSETS) if build >= first), None) if build < 37000 else None


def component(name: str) -> str | None:
    """The Visual Studio Installer's id for a toolset."""
    minor = int(name.split(".")[1])
    release = {29: "16.11", 50: "18.0"}.get(minor) or (f"17.{minor - 30}" if 30 <= minor <= 44 else None)
    return f"Microsoft.VisualStudio.Component.VC.14.{minor}.{release}.x86.x64" if release else None


def installed() -> dict[str, list[tuple[int, Path]]]:
    """toolset -> (compiler build, folder) of every copy under Visual Studio's folders."""
    out: dict[str, list[tuple[int, Path]]] = {}
    for root in filter(None, (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"))):
        for folder in Path(root, "Microsoft Visual Studio").glob("*/*/VC/Tools/MSVC/*"):
            parts = folder.name.split(".")
            if len(parts) == 3 and (folder / "bin" / "Hostx64" / "x64" / "cl.exe").is_file():
                out.setdefault(f"{parts[0]}.{parts[1]}", []).append((int(parts[2]), folder))
    return out


def describe(build: int) -> dict:
    name = toolset(build)
    copies = sorted(installed().get(name, []), key=lambda c: abs(c[0] - build)) if name else []
    found = copies[0] if copies else None
    return {"build": build, "toolset": name, "installed": str(found[1]) if found else None,
            "installed_build": found[0] if found else None, "exact": bool(found and found[0] == build),
            "component": component(name) if name else None}


def install(name: str) -> None:
    """Start Visual Studio's installer adding a toolset. Windows asks the user to allow it: that is their yes."""
    part = component(name)
    programs = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Microsoft Visual Studio", "Installer")
    if os.name != "nt" or not part or not (programs / "setup.exe").is_file():
        raise ValueError("Visual Studio's installer isn't here: install Visual Studio Build Tools first")
    where = subprocess.run([str(programs / "vswhere.exe"), "-latest", "-products", "*", "-property", "installationPath"],
                           capture_output=True, text=True, creationflags=NO_WINDOW, timeout=60).stdout.strip()
    if not where:
        raise ValueError("no Visual Studio installation to add the toolset to")
    said = f'modify --installPath "{where}" --add {part} --passive --norestart'
    if ctypes.windll.shell32.ShellExecuteW(None, "runas", str(programs / "setup.exe"), said, None, 1) <= 32:
        raise ValueError("the installer wasn't started (Windows' permission was declined)")
