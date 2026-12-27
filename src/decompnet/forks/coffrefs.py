"""The addresses a 32-bit x86 function's instructions hold, read from the COFF objects themselves.

An x86 instruction can hold two addresses, where it writes and what (`mov dword ptr [hook], offset callback`), and
objdiff keeps one relocation per instruction: the second read `0x0`, in the original's column too, and wasn't compared.
So a function that installs a callback looked like one that clears it: agents spent days on a store of zero no C could
match, and a plain 0 there counted as a match (13 functions of one Xbox game).
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from ..coffobj import HEADER, HEADER_BYTES, MACHINE_I386, RELOC_BYTES, SECTION_BYTES, SYMBOL_BYTES

DIR32 = 6
_FUNCTION, _LABEL = 0x20, 6  # a symbol's type and storage class
_LAST_NUMBER = re.compile(r"(,\s*)(?:0x[0-9a-fA-F]+|\d+)$")


@dataclass
class Function:
    size: int
    addresses: dict[int, str] = field(default_factory=dict)  # offset in the function -> what is held there

    def within(self, at: int, size: int) -> list[str]:
        """What the instruction of `size` bytes at `at` holds, in order."""
        return [self.addresses[o] for o in range(at, at + size) if o in self.addresses]


@lru_cache(maxsize=256)
def _read(path: str, _mtime: int, _size: int) -> dict[str, Function]:
    obj = Path(path).read_bytes()
    if len(obj) < HEADER_BYTES or struct.unpack_from("<H", obj, 0)[0] != MACHINE_I386:
        return {}
    _, count, _, table, symbols, optional, _ = struct.unpack_from(HEADER, obj, 0)
    strings = table + SYMBOL_BYTES * symbols
    syms, k = [], 0
    while k < symbols:
        raw, value, section, kind, storage, aux = struct.unpack_from("<8sIhHBB", obj, table + SYMBOL_BYTES * k)
        if raw[:4] == b"\0\0\0\0":
            at = strings + struct.unpack_from("<I", raw, 4)[0]
            raw = obj[at:obj.index(b"\0", at)]
        syms.append((raw.rstrip(b"\0").decode("latin-1"), value, section, kind, storage))
        syms.extend([("", 0, 0, 0, 0)] * aux)
        k += 1 + aux
    out: dict[str, Function] = {}
    for i in range(count):
        sec, _, _, size, data, relocs, _, nrelocs = struct.unpack_from(
            "<8sIIIIIIH", obj, HEADER_BYTES + optional + SECTION_BYTES * i)
        if sec.rstrip(b"\0").endswith(b"$x"):  # an unwind funclet, which may have its function's name
            continue
        starts = sorted((value, name) for name, value, section, kind, storage in syms
                        if section == i + 1 and kind == _FUNCTION and storage != _LABEL)
        held = []
        for r in range(nrelocs):
            off, index, kind = struct.unpack_from("<IIH", obj, relocs + RELOC_BYTES * r)
            if kind == DIR32 and index < len(syms):
                held.append((off, syms[index]))
        for n, (start, name) in enumerate(starts):
            end = next((s for s, _ in starts[n + 1:] if s > start), size)
            fn = Function(end - start)
            for off, (label, value, section, *_) in held:
                if start <= off < end:
                    # a label of the compiler's or the delinker's in this very function: a place in it
                    own = section == i + 1 and start <= value < end and (label.startswith("$") or label == name)
                    plus = struct.unpack_from("<I", obj, data + off)[0] + (value - start if own else 0)
                    fn.addresses[off - start] = (name if own else label) + (f"+0x{plus:X}" if plus else "")
            out.setdefault(name, fn)
    return out


def functions(path: Path | None) -> dict[str, Function]:
    """The functions of a 32-bit x86 COFF object by symbol; none for any other object, or one that can't be read."""
    if path is None:
        return {}
    try:
        st = path.stat()
        return _read(str(path), st.st_mtime_ns, st.st_size)
    except (OSError, ValueError, IndexError, struct.error):
        return {}


def show(text: str, held: list[str]) -> str:
    """An instruction as objdiff prints it, with the second address it holds in place of the number shown for it."""
    return _LAST_NUMBER.sub(lambda m: m.group(1) + held[1], text) if len(held) > 1 else text


def plain_numbers(theirs: Function | None, yours: Function | None) -> list[tuple[int, str]]:
    """(offset, what the original holds there) where the original holds an address and yours a plain number, for two
    functions whose instructions match."""
    if theirs is None or yours is None:
        return []
    return [(off, name) for off, name in sorted(theirs.addresses.items())
            if off not in yours.addresses and off + 4 <= yours.size]
