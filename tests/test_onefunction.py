"""A function taken out of a large target object compares as it did in it (forks/onefunction.py)."""

import io
import struct

from elftools.elf.elffile import ELFFile

from decompnet.forks import onefunction

BL, ADDR16_LO, REL24 = 0x48000001, 4, 10


def _unit(relocs, extra=()) -> bytes:
    """Two functions, f (8 bytes) and g (12), in one .text; `relocs`: (offset, symbol index, type, addend).
    Symbols: 1 the section, 2 f, 3 g, 4 an outside variable."""
    code = b"".join(struct.pack(">I", w) for w in (BL, 0x4E800020, BL, 0x38630000, 0x4E800020))
    strings = b"\0f\0g\0lbl\0"
    symbols = bytes(16) + b"".join(struct.pack(">IIIBBH", *s) for s in (
        (0, 0, 0, 3, 0, 1), (1, 0, 8, 0x12, 0, 1), (3, 8, 12, 0x12, 0, 1), (5, 0, 0, 0x10, 0, 0)))
    rela = b"".join(struct.pack(">IIi", at, i << 8 | kind, plus) for at, i, kind, plus in relocs)
    parts = [(1, 6, code, 0, 0, 0), (4, 0, rela, 3, 1, 12), (2, 0, symbols, 4, 2, 16), (3, 0, strings, 0, 0, 0)]
    body, heads = b"", bytes(40)
    for kind, flags, held, link, info, entry in parts:
        heads += struct.pack(">IIIIIIIIII", 0, kind, flags, 0, 52 + len(body), len(held), link, info, 4, entry)
        body += held + bytes(-len(held) % 4)
    return struct.pack(">16sHHIIIIIHHHHHH", b"\x7fELF\x01\x02\x01".ljust(16, b"\0"), 1, 20, 1, 0, 0, 52 + len(body), 0x80000000,
                       52, 0, 0, 40, 5, 4) + body + heads


def _read(path):
    elf = ELFFile(io.BytesIO(path.read_bytes()))
    symbols = elf.get_section_by_name(".symtab")
    text = elf.get_section_by_name(".text").data()
    held = [(r["r_offset"], symbols.get_symbol(r["r_info_sym"]).name, r["r_info_type"], r["r_addend"])
            for r in elf.get_section_by_name(".rela.text").iter_relocations()]
    return text, held, {s.name: (s["st_size"], s["st_shndx"]) for s in symbols.iter_symbols() if s.name}


def test_a_function_keeps_its_code_and_what_it_refers_to(tmp_path):
    unit = tmp_path / "unit.o"
    unit.write_bytes(_unit([(0, 3, REL24, 0), (8, 2, REL24, 0), (14, 4, ADDR16_LO, 6)]))
    text, held, names = _read(onefunction.target(unit, "g", tmp_path / "alone"))
    assert text == struct.pack(">3I", BL, 0x38630000, 0x4E800020)
    assert held == [(0, "f", REL24, 0), (6, "lbl", ADDR16_LO, 6)]
    assert names == {"g": (12, 1), "f": (0, "SHN_UNDEF"), "lbl": (0, "SHN_UNDEF")}


def test_a_place_in_the_function_itself_is_named_by_it(tmp_path):
    unit = tmp_path / "unit.o"
    unit.write_bytes(_unit([(14, 1, ADDR16_LO, 16)]))  # the section + 16: g + 8
    assert _read(onefunction.target(unit, "g", tmp_path / "alone"))[1] == [(6, "g", ADDR16_LO, 8)]


def test_what_cant_be_taken_out_is_compared_in_the_unit(tmp_path):
    unit = tmp_path / "unit.o"
    unit.write_bytes(_unit([(14, 1, ADDR16_LO, 4)]))  # a place in another function, by the section alone
    assert onefunction.target(unit, "g", tmp_path / "alone") == unit
    assert onefunction.target(unit, "h", tmp_path / "alone") == unit
    unit.write_bytes(b"\x4c\x01")
    assert onefunction.target(unit, "g", tmp_path / "alone") == unit


def test_it_is_taken_out_again_when_the_unit_is_built_again(tmp_path):
    unit = tmp_path / "unit.o"
    unit.write_bytes(_unit([]))
    first = onefunction.target(unit, "g", tmp_path / "alone")
    assert onefunction.target(unit, "g", tmp_path / "alone") == first
    unit.write_bytes(_unit([(8, 2, REL24, 0)]) + b"\0")
    again = onefunction.target(unit, "g", tmp_path / "alone")
    assert again != first and not first.exists() and len(_read(again)[1]) == 1
