"""Xbox 360: PowerPC programs (XEX) built with Microsoft's Visual C++ for Xbox 360, PROJECT mode. Only lightly touched on:
not finished, and not planned to be.

The import takes a default.xex (one already patched with a title update too), has jeff (github.com/rjkiv/jeff) split
it into COFF objects, cuts the code into small units, and writes a project whose src/ objdiff judges against them.
The whole program is not rebuilt: a match is per function.

- container.py: default.xex out of a package or disc image; xexpatch.py: applies a title update.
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
    own_drafts = True  # autopilot's: Ghidra's, from the program's raw code (drafts.py)
    packs = (("ghidra", "drafts of its functions for autopilot (540 MB, needs Java 21+)"),
             ("mwcc", "the Xbox 360 compilers, in the decomp community's compiler archive (proprietary)"),
             ("jeff", "splits an Xbox 360 program into the objects functions are compared with"))
    guides = ("ppc", "xbox360", "cpp")
    ram = (0x82000000, 0x90000000)

    import_options = (("title_update", "Title update (optional): the path to the update file", ()),)  # () : typed

    def sniff(self, head: bytes, file) -> bool:
        if head[:4] == b"XEX2":
            return True
        if not isinstance(file, Path):
            return False
        from . import container

        return container.is_game(file)  # (a package or disc image with default.xex: asked before the Xbox's discs)

    def upload_name(self, data: bytes) -> str:
        return "default.xex"

    def game_info(self, game: Path) -> dict:
        from . import scratch

        return scratch.game_info(game)

    def game_info_with(self, game: Path, options: dict) -> dict:
        """The game as these import options make it: patched with a title update, it is a different project."""
        from . import scratch

        return scratch.game_info(game, options.get("title_update", ""))

    def identity(self, path: Path) -> str | None:
        from ...forks.project import ForkError
        from . import container

        if not container.is_game(path):
            return None
        try:
            return hashlib.sha1(container.program(path)[0]).hexdigest()
        except (ForkError, OSError):
            return None

    def create_project(self, root: Path, game: Path, *, compiler: str | None = None, log=print,
                       title_update: str = "") -> dict:
        from . import scratch

        return scratch.create(root, game, compiler=compiler, log=log, title_update=title_update)

    def tool_args(self) -> list[str]:
        from . import scratch

        return scratch.tool_args()

    def ghidra_drafts(self, fp) -> dict[str, str]:
        from . import drafts

        return drafts.drafts(fp.root)

    def compilable_draft(self, fp, symbol: str, draft: str, known: str = "") -> tuple[str, str] | None:
        from . import drafts

        return drafts.compilable(symbol, draft, known)

    def function_addresses(self, fp) -> dict[tuple[str, str], int]:
        """jeff names a function it has no name for after its address."""
        out = {}
        for unit in fp.units():
            if unit.target and unit.target.exists():
                for found in set(re.findall(rb"fn_([0-9A-F]{8})", unit.target.read_bytes())):
                    out[(unit.name, "fn_" + found.decode())] = int(found, 16)
        return out


XBOX360 = Xbox360()
