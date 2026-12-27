"""Windows runs a 32-bit program with no manifest, as compilers of the 1990s and 2000s are, with "UAC file
virtualization", and that keeps some of the folders the program looks into open for good: 8 to 14 a run of Visual
C++ 7.1. An Xbox game's agents made it 5.2 million in 30 hours, 21 GB of kernel memory that no program is shown using
and only a restart gives back; agents then started without their tools, and the computer stalled. A manifest beside
the program turns the virtualization off. What it compiles stays the same."""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
    <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
  </requestedPrivileges></security></trustInfo>
</assembly>
"""
I386 = 0x14C
PE_AT = 0x3C  # where a program says its PE header is
SECOND = 10**9


def without_manifest(program: Path) -> bool:
    """Whether Windows takes it for one of the old ones: a 32-bit program that doesn't say what rights it runs with."""
    data = program.read_bytes()
    if data[:2] != b"MZ" or len(data) < PE_AT + 4:
        return False
    at, = struct.unpack_from("<I", data, PE_AT)
    return data[at:at + 4] == b"PE\0\0" and struct.unpack_from("<H", data, at + 4) == (I386,) \
        and b"requestedExecutionLevel" not in data


def add_manifests(folder: Path) -> int:
    """A manifest beside every old program under `folder` that has none; how many it added. (Windows only.)"""
    if sys.platform != "win32":
        return 0
    added = 0
    for program in folder.rglob("*"):
        manifest = program.with_name(program.name + ".manifest")
        if program.suffix.lower() != ".exe" or manifest.exists():
            continue
        try:
            if not without_manifest(program):
                continue
            manifest.write_text(MANIFEST, encoding="utf-8")
            # Windows remembers a program it has run without a manifest by the program's date
            times = program.stat()
            os.utime(program, ns=(times.st_atime_ns, times.st_mtime_ns + SECOND))
            added += 1
        except OSError:  # in use, or a folder we may not write to: it still compiles
            continue
    return added
