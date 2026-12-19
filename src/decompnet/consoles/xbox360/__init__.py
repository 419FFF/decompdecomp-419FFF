"""Xbox 360: PowerPC programs (XEX) built with Microsoft's Visual C++ for Xbox 360, PROJECT mode. Only lightly touched on:
not finished, and not planned to be.

The import takes a default.xex (one already patched with a title update too), has jeff (github.com/rjkiv/jeff) split
it into COFF objects, cuts the code into small units, and writes a project whose src/ objdiff judges against them.
The whole program is not rebuilt: a match is per function.

- scratch.py: reads the XEX's header (title id, compiler version) and writes the project.
- project_template/tools/configure.py: splits, cuts, writes build.ninja and objdiff.json.
- guides/xbox360.md: what agents read about matching this compiler's code.

Public decomps of Xbox 360 games are forked like any other (forks/).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .. import BETA, PROJECT, Compiler, Console


class Xbox360(Console):
    id = "xbox360"
    name = "Xbox 360"
    short = "Xbox 360"
    status = BETA
    arch = "ppc"
    big_endian = True
    mode = PROJECT
    layout = "jeff"
    compilers = (Compiler("X360/16.00.11886.00", "Visual C++ 16.00.11886 for Xbox 360", "games from 2010 on"),
                 Compiler("X360/14.00.2110", "Visual C++ 14.00.2110 for Xbox 360", "earlier games"))
    packs = (("mwcc", "the Xbox 360 compilers, in the decomp community's compiler archive (proprietary)"),
             ("jeff", "splits an Xbox 360 program into the objects functions are compared with"))
    guides = ("ppc", "xbox360", "cpp")
    ram = (0x82000000, 0x90000000)

    def sniff(self, head: bytes, file) -> bool:
        return head[:4] == b"XEX2"

    def upload_name(self, data: bytes) -> str:
        return "default.xex"

    def game_info(self, game: Path) -> dict:
        from . import scratch

        return scratch.game_info(game)

    def identity(self, path: Path) -> str | None:
        with open(path, "rb") as f:
            if f.read(4) != b"XEX2":
                return None
        return hashlib.sha1(Path(path).read_bytes()).hexdigest()

    def create_project(self, root: Path, game: Path, *, compiler: str | None = None, log=print) -> dict:
        from . import scratch

        return scratch.create(root, game, compiler=compiler, log=log)

    def tool_args(self) -> list[str]:
        from . import scratch

        return scratch.tool_args()

    def function_addresses(self, fp) -> dict[tuple[str, str], int]:
        """jeff names a function it has no name for after its address."""
        out = {}
        for unit in fp.units():
            if unit.target and unit.target.exists():
                for found in set(re.findall(rb"fn_([0-9A-F]{8})", unit.target.read_bytes())):
                    out[(unit.name, "fn_" + found.decode())] = int(found, 16)
        return out


XBOX360 = Xbox360()
