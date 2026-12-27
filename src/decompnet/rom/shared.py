"""Variables a candidate defines itself where the game's functions share one.

The judge places data the candidate defines at the address the original's code uses there, which is right for a string,
a constant or a function's own static. A `static int count;` in place of the game's variable was placed the same way
and matched, though the other functions that use the game's would never see what this one writes.
"""

from __future__ import annotations

import re
from io import BytesIO
from typing import Callable

from elftools.elf.elffile import ELFFile

from ..elfobj import symbol_at

_WRITE = 1
_GENERATED = re.compile(r"@\d+|\.?L[A-Z]*\d+|jtbl\w*|__\w+")


def private(obj: bytes, placements: dict[str, dict[int, int]], users: Callable[[int], tuple[str, list[str]]]) -> list[str]:
    """What's wrong with them, each in a line. `users`: an address -> (the variable's name, the other functions that
    refer to it), asked only for a variable that can be written and has a name in the C."""
    if not placements:
        return []
    elf = ELFFile(BytesIO(obj))
    symtab = elf.get_section_by_name(".symtab")
    found = []
    for name, places in placements.items():
        index = elf.get_section_index(name)
        if index is None or not elf.get_section(index)["sh_flags"] & _WRITE:
            continue
        for offset, address in sorted(places.items()):
            named = symbol_at(symtab, index, offset)
            if not named or _GENERATED.fullmatch(named[0]):
                continue
            theirs, others = users(address)
            if others:
                found.append(f"`{named[0]}` is a variable of your own, where the game has {theirs}, which {others[0]}"
                             f"{f' and {len(others) - 1} more' if len(others) > 1 else ''} use too and wouldn't see "
                             f"change: declare the game's (`extern ... {theirs};`) and use that")
    return list(dict.fromkeys(found))
