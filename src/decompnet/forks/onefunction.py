"""One function of a large target object, as an object of its own.

objdiff reads both objects whole and prints every function of them. A game split into one unit (a GameCube game's
5,600 functions, 3.8 MB) took 8 to 12 seconds a comparison, one at a time, and ten agents waited 45 to 60 seconds for
each compile. A function that is compiled alone needs nothing of the unit but its own code and what that refers to.
"""

from __future__ import annotations

import struct
import threading
from bisect import bisect_left
from functools import lru_cache
from pathlib import Path

_EHDR, _SHDR, _SYM, _RELA = ">16sHHIIIIIHHHHHH", ">IIIIIIIIII", ">IIIBBH", ">IIi"
_HEAD, _SECTION, _SYMBOL, _RELOC = 52, 40, 16, 12
_RELA_TYPE, _SYMTAB = 4, 2
_FUNC, _SECTION_SYMBOL, _GLOBAL = 2, 3, 0x10
_lock = threading.Lock()


class _Unit:
    """A 32-bit big-endian ELF object's functions, and the relocations of the section each is in."""

    def __init__(self, data: bytes):
        head = struct.unpack_from(_EHDR, data, 0)
        if head[0][:6] != b"\x7fELF\x01\x02":
            raise ValueError("not a 32-bit big-endian ELF object")
        self.data, self.machine, self.flags = data, head[2], head[7]
        sections = [struct.unpack_from(_SHDR, data, head[6] + _SECTION * i) for i in range(head[12])]
        table = next(s for s in sections if s[1] == _SYMTAB)
        self.names = sections[table[6]]
        self.symbols = [struct.unpack_from(_SYM, data, table[4] + _SYMBOL * i) for i in range(table[5] // _SYMBOL)]
        self.sections = sections
        self.relocs: dict[int, list] = {}
        for s in sections:
            if s[1] == _RELA_TYPE:
                self.relocs.setdefault(s[7], []).extend(struct.iter_unpack(_RELA, data[s[4]:s[4] + s[5]]))
        for found in self.relocs.values():
            found.sort()
        self.functions = {self.name(s): s for s in self.symbols if s[3] & 15 == _FUNC and s[2] and s[5]}

    def name(self, symbol: tuple) -> str:
        at = self.names[4] + symbol[0]
        return self.data[at:self.data.index(b"\0", at)].decode("latin-1")

    def alone(self, name: str) -> bytes | None:
        """An object with this function only; None when it refers to something that has no name to refer to it by."""
        if (fn := self.functions.get(name)) is None:
            return None
        _, start, size, _, _, number = fn
        relocs, names, out = self.relocs.get(number, []), {name: 1}, []
        for at, info, addend in relocs[bisect_left(relocs, (start,)):bisect_left(relocs, (start + size,))]:
            symbol = self.symbols[info >> 8]
            label = self.name(symbol)
            if symbol[3] & 15 == _SECTION_SYMBOL:
                if symbol[5] != number or not start <= symbol[1] + addend < start + size:
                    return None
                label, addend = name, symbol[1] + addend - start  # a place in the function itself
            elif not label:
                return None
            out.append(struct.pack(_RELA, at - start, names.setdefault(label, len(names) + 1) << 8 | info & 0xFF, addend))
        section = self.sections[number]
        code = self.data[section[4] + start:section[4] + start + size]
        strings, symbols = bytearray(b"\0"), bytearray(_SYMBOL)
        for label in names:
            own = label == name
            symbols += struct.pack(_SYM, len(strings), 0, size if own else 0, _GLOBAL | (_FUNC if own else 0), 0, 1 if own else 0)
            strings += label.encode("latin-1") + b"\0"
        shown = b"\0.text\0.rela.text\0.symtab\0.strtab\0.shstrtab\0"
        parts = [(b".text", 1, 6, code, 0, 0, 4, 0), (b".rela.text", _RELA_TYPE, 0, b"".join(out), 3, 1, 4, _RELOC),
                 (b".symtab", _SYMTAB, 0, bytes(symbols), 4, 1, 4, _SYMBOL), (b".strtab", 3, 0, bytes(strings), 0, 0, 1, 0),
                 (b".shstrtab", 3, 0, shown, 0, 0, 1, 0)]
        body, heads = bytearray(), bytearray(_SECTION)
        for label, kind, flags, held, link, info, align, entry in parts:
            body += bytes(-len(body) % 4)
            heads += struct.pack(_SHDR, shown.index(b"\0" + label + b"\0") + 1, kind, flags, 0, _HEAD + len(body), len(held),
                                 link, info, align, entry)
            body += held
        body += bytes(-len(body) % 4)
        ident = b"\x7fELF\x01\x02\x01".ljust(16, b"\0")
        return struct.pack(_EHDR, ident, 1, self.machine, 1, 0, 0, _HEAD + len(body), self.flags, _HEAD, 0, 0, _SECTION,
                           len(parts) + 1, len(parts)) + bytes(body) + bytes(heads)


@lru_cache(maxsize=2)
def _read(path: str, _mtime: int, _size: int) -> _Unit:
    return _Unit(Path(path).read_bytes())


def target(unit: Path, symbol: str, folder: Path) -> Path:
    """The object to compare `symbol` with: its own, kept in `folder` while the unit's object stays as it is; the
    unit's when it can't be taken out."""
    try:
        st = unit.stat()
        to = folder / f"{symbol}.{st.st_mtime_ns:x}.o"
        if to.is_file():
            return to
        with _lock:
            made = _read(str(unit), st.st_mtime_ns, st.st_size).alone(symbol)
            if made is None:
                return unit
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.glob(f"{symbol}.*.o"):
                old.unlink(missing_ok=True)
            part = to.with_suffix(".part")
            part.write_bytes(made)
            part.replace(to)
        return to
    except (OSError, ValueError, IndexError, StopIteration, struct.error):
        return unit
