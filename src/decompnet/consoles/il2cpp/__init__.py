"""Unity IL2CPP games for Windows: the C++ IL2CPP made of the game's C#, built with Visual C++, PROJECT mode.

Only the game's own code (Assembly-CSharp) is split out and counted; Unity's and .NET's is named where the game calls
it. A match is per function: the program as a whole is not rebuilt.

- scratch.py: reads GameAssembly.dll and its metadata (Il2CppDumper) and writes the project.
- split.py: the game's functions as COFF objects with named references.
- ../../msvc_needed.py: which Visual C++ the game needs.
- guides/il2cpp.md: what agents read about matching IL2CPP's C++.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .. import BETA, PROJECT, Compiler, Console


class Il2Cpp(Console):
    id = "il2cpp"
    name = "Unity IL2CPP"
    short = "IL2CPP"
    status = BETA
    arch = "x86"
    big_endian = False
    mode = PROJECT
    layout = "il2cpp"
    compilers = (Compiler("MSVC", "Visual C++ (the version the game was built with)", "IL2CPP games"),)
    guides = ("x86", "il2cpp", "cpp")
    own_drafts = True  # autopilot's: Ghidra's (drafts.py)
    packs = (("ghidra", "drafts of its functions for autopilot (540 MB, needs Java 21+)"),)
    ram = (0x180000000, 0x190000000)

    def sniff(self, head: bytes, file) -> bool:
        from . import scratch

        return head[:2] == b"MZ" and isinstance(file, Path) and scratch.is_il2cpp(file)

    def program_in(self, folder: Path) -> Path | None:
        found = folder / "GameAssembly.dll"
        return found if found.is_file() else None

    def upload_name(self, data: bytes) -> str:
        return "GameAssembly.dll"

    def game_info(self, game: Path) -> dict:
        from . import scratch

        return scratch.game_info(game)

    def identity(self, path: Path) -> str | None:
        from . import scratch

        return hashlib.sha1(Path(path).read_bytes()).hexdigest() if scratch.is_il2cpp(path) else None

    def create_project(self, root: Path, game: Path, *, compiler: str | None = None, log=print) -> dict:
        from . import scratch

        return scratch.create(root, game, log=log)

    def ghidra_drafts(self, fp) -> dict[str, str]:
        from . import drafts

        return drafts.drafts(fp.root)

    def compilable_draft(self, fp, symbol: str, draft: str, known: str = "") -> tuple[str, str] | None:
        from . import drafts

        return drafts.compilable(fp.root, symbol, draft, known)

    def function_addresses(self, fp) -> dict[tuple[str, str], int]:
        out = {}
        for unit in fp.units():
            if unit.target and unit.target.exists():
                for m in re.finditer(rb"([A-Za-z0-9_]+__[A-Za-z0-9_]*_([0-9A-F]{4,8}))\0", unit.target.read_bytes()):
                    out[(unit.name, m[1].decode())] = 0x180000000 + int(m[2], 16)
        return out


IL2CPP = Il2Cpp()
