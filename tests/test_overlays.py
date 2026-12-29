"""PlayStation 2 overlays (consoles/ps2/overlays.py): code in other files of a disc, placed at the address it's loaded at
from its own calls, and split with the program, as a segment of its own."""

import io
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from decompnet import consoles, toolchains
from decompnet.consoles.ps2 import overlays
from decompnet.rom import Picked, split

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "projects" / "demo-ps2"
EXE = DEMO / "build" / "SLUS_999.99"
NOP, JR_RA = 0, 0x03E00008
OVERLAY_AT = 0x00400000  # above the demo program (linked at 0x00100000), where a game would load one
needs_demo = pytest.mark.skipif(toolchains.installed("ee-gcc-2.96") is None or toolchains.installed("binutils-mips") is None,
                                reason="needs ee-gcc-2.96 and binutils-mips to build the PS2 demo")


@pytest.fixture(scope="module")
def exe() -> bytes:
    if not EXE.exists():
        subprocess.run([sys.executable, str(DEMO / "build.py")], check=True)
    return EXE.read_bytes()


def _overlay(base: int, count: int) -> bytes:
    """`count` little functions at `base` (little-endian), each calling the next."""
    words = []
    for i in range(count):
        callee = base + ((i + 1) % count) * 32
        words += [0x27BDFFE8, 0xAFBF0014, 0x0C000000 | ((callee >> 2) & 0x03FFFFFF), NOP, 0x8FBF0014, 0x27BD0018,
                  JR_RA, NOP]
    return struct.pack(f"<{len(words)}I", *words)


def test_an_overlay_is_placed_at_its_load_address():
    data = bytes(64) + _overlay(OVERLAY_AT + 0x40, 60)  # a little header before its code, as overlay files often have
    assert overlays.place(data, [(0x00100000, 0x00150000)]) == (OVERLAY_AT, 64)
    assert overlays.place(data, [(0x003F0000, 0x00420000)]) is None  # over the resident program: no


def test_overlays_keep_the_programs_padding(tmp_path):
    """The overlays go after the program's image; the padding between the program's segments stays (a game whose
    engine sits above its .bss has some: dropped, its segments ran over each other's addresses)."""
    import yaml

    segments = [{"name": "cod", "type": "code", "start": 0, "vram": 0x100000, "subsegments": [[0, "asm", "cod"]]},
                [0x10, "pad"], {"name": "far", "type": "code", "start": 0x20, "vram": 0x400000,
                                "subsegments": [[0x20, "asm", "far"]]}, [0x30]]
    config = tmp_path / "game.yaml"
    config.write_text(yaml.safe_dump({"sha1": "0", "options": {}, "segments": segments}, sort_keys=False))
    (tmp_path / "game.rom").write_bytes(bytes(0x30))
    out = overlays.add_to_config(config, tmp_path, "game.rom", [("battle", _overlay(OVERLAY_AT, 4), OVERLAY_AT, 0)],
                                 log=lambda *_: None)
    written = yaml.safe_load(config.read_text())["segments"]
    assert written[:3] == segments[:3] and written[4]["name"] == "ovl_battle"
    assert written[3] == [0x30, "pad"]  # the program's end: what follows up to the overlay is padding, not its data
    assert written[-1] == [len((tmp_path / out).read_bytes())] and [0x30] not in written  # one end: the new one


def test_ps2_elf_overlays_say_where_they_go():
    code = _overlay(0x00400000, 40)
    phoff = 52
    elf = bytearray(b"\x7fELF\x01\x01\x01" + bytes(9))
    elf += struct.pack("<HHIIIIIHHHHHH", 2, 8, 1, 0x00400000, phoff, 0, 0, 52, 32, 1, 0, 0, 0)
    elf += struct.pack("<8I", 1, 0x100, 0x00400000, 0x00400000, len(code), len(code), 5, 0x10)
    elf += bytes(0x100 - len(elf)) + code
    assert overlays.elf_segments(bytes(elf)) == [(0x00400000, code)]
    irx = bytearray(elf)
    irx[16:18] = struct.pack("<H", 0xFF80)  # an IOP module: relocatable, left out
    assert overlays.elf_segments(bytes(irx)) is None


@needs_demo
def test_overlays_are_split_with_the_program(tmp_path, exe):
    (tmp_path / "game.elf").write_bytes(exe)
    # two overlays that load at the same address (only one is in memory at a time)
    found = [("battle", _overlay(OVERLAY_AT, 30), OVERLAY_AT, 0), ("field", _overlay(OVERLAY_AT, 20), OVERLAY_AT, 0)]
    picked = Picked("ps2", exe, "game.elf", {}, False, overlays=found)
    res = split.split_rom(tmp_path, "game.elf", consoles.get("ps2"), picked, log=lambda *_: None)
    names = {f.name for f in res.functions}
    assert "func_00400000" in names or "ovl_battle_func_00400000" in names
    battle = [f for f in res.functions if f.segment == "ovl_battle"]
    field = [f for f in res.functions if f.segment == "ovl_field"]
    assert len(battle) == 30 and len(field) == 20
    assert len({f.name for f in battle + field}) == 50  # same addresses, names of their own
    assert ".overlays." in res.image  # a working copy of the image with the overlays after the program


def test_overlays_inside_an_archive_are_found_and_placed():
    """A game can keep its areas' code inside one big archive (models, sounds and code of each area, one after
    another): each stretch of code is placed by its own calls, and the same code a second time is kept once."""
    from decompnet.consoles.ps2 import disc

    filler = bytes(range(256)) * 512  # 128 KiB of an area's other files: no code
    code = _overlay(OVERLAY_AT, 80)
    archive = filler + code + filler + code + filler
    image = _iso({"SLUS_999.99": b"\x7fELF", "AREAS.DAT": archive})
    found = overlays.find(disc._Disc(image), "SLUS_999.99", (0x00100000, 0x00150000))
    assert [(name, at, len(data)) for name, data, at, _ in found] == [(f"areas_{len(filler):x}", OVERLAY_AT, len(code))]
    assert found[0][1] == code


def test_embedded_overlay_keeps_preceding_jump_tables(tmp_path):
    """Switch jump tables immediately before an embedded overlay's first function stay attached as `rodata`,
    across small zero alignment padding, without swallowing leading zeros or unrelated data."""
    import yaml

    from decompnet.consoles.ps2 import disc

    filler = bytes(range(256)) * 512
    code = _overlay(OVERLAY_AT, 80)
    table_1 = struct.pack("<4I", OVERLAY_AT, OVERLAY_AT + 0x20, OVERLAY_AT + 0x40, OVERLAY_AT + 0x60)
    table_2 = struct.pack("<4I", OVERLAY_AT + 0x80, OVERLAY_AT + 0xA0, OVERLAY_AT + 0xC0, OVERLAY_AT + 0xE0)
    tables = table_1 + bytes(8) + table_2 + bytes(4)
    # 12 bytes of leading zeros before table_1 must NOT be pulled in
    archive = filler + bytes(12) + tables + code + filler
    table_start = len(filler) + 12
    code_start = table_start + len(tables)
    table_vram = OVERLAY_AT - len(tables)

    assert overlays.embedded(archive, [(0x00100000, 0x00150000)]) == [
        (table_start, table_start + len(tables) + len(code), table_vram, len(tables))
    ]

    image = _iso({"SLUS_999.99": b"\x7fELF", "AREAS.DAT": archive})
    found = overlays.find(disc._Disc(image), "SLUS_999.99", (0x00100000, 0x00150000))
    assert len(found) == 1
    name, blob, vram, code_at, sections = found[0]
    assert (name, vram, code_at, sections) == (
        f"areas_{code_start:x}", table_vram, len(tables), [(0, "rodata"), (len(tables), "c")]
    )
    assert blob == tables + code

    config = tmp_path / "game.yaml"
    config.write_text(yaml.safe_dump({"sha1": "0", "options": {}, "segments": [[0x10]]}, sort_keys=False))
    (tmp_path / "game.rom").write_bytes(bytes(0x10))
    overlays.add_to_config(config, tmp_path, "game.rom", found, log=lambda *_: None)
    seg = yaml.safe_load(config.read_text())["segments"][1]
    assert seg["vram"] == table_vram
    assert seg["subsegments"] == [
        [seg["start"], "rodata", f"ovl_{name}/000000"],
        [seg["start"] + len(tables), "c", f"ovl_{name}"],
    ]


def test_embedded_overlay_jump_table_boundaries():
    """Stray pointers, big zero gaps, `known`, `ram`, and previous overlays stop backward table scanning."""
    filler = bytes(range(256)) * 512
    code = _overlay(OVERLAY_AT, 80)
    real_table = struct.pack("<3I", OVERLAY_AT, OVERLAY_AT + 0x20, OVERLAY_AT + 0x40)
    stray = struct.pack("<2I", OVERLAY_AT, OVERLAY_AT + 0x20)

    # Fewer than TABLE_MIN pointers right before the code are ignored.
    archive_stray = filler + stray + code + filler
    assert overlays.embedded(archive_stray, [(0x00100000, 0x00150000)]) == [
        (len(filler) + len(stray), len(filler) + len(stray) + len(code), OVERLAY_AT, 0)
    ]

    # A zero gap larger than TABLE_PAD stops before an earlier unrelated table.
    earlier = struct.pack("<4I", OVERLAY_AT, OVERLAY_AT + 0x20, OVERLAY_AT + 0x40, OVERLAY_AT + 0x60)
    archive_gap = filler + earlier + bytes(overlays.TABLE_PAD + 4) + real_table + code + filler
    start = len(filler) + len(earlier) + overlays.TABLE_PAD + 4
    assert overlays.embedded(archive_gap, [(0x00100000, 0x00150000)]) == [
        (start, start + len(real_table) + len(code), OVERLAY_AT - len(real_table), len(real_table))
    ]

    # Overlapping `known` blocks extending into that range without dropping the overlay itself.
    six_entry = struct.pack("<6I", *(OVERLAY_AT + 0x20 * i for i in range(6)))
    archive_known = filler + six_entry + code + filler
    known = [(0x00100000, 0x00150000), (OVERLAY_AT - len(six_entry), OVERLAY_AT - 12)]
    assert overlays.embedded(archive_known, known) == [
        (len(filler) + len(six_entry) - 12, len(filler) + len(six_entry) + len(code), OVERLAY_AT - 12, 12)
    ]

    # When `known` leaves fewer than TABLE_MIN words, none are pulled in.
    known_tight = [(0x00100000, 0x00150000), (OVERLAY_AT - len(six_entry), OVERLAY_AT - 4)]
    assert overlays.embedded(archive_known, known_tight) == [
        (len(filler) + len(six_entry), len(filler) + len(six_entry) + len(code), OVERLAY_AT, 0)
    ]

    # `ram` lower bound stops extending below ram[0].
    assert overlays.embedded(archive_known, [(0x00100000, 0x00150000)], ram=(OVERLAY_AT - 12, 0x02000000)) == [
        (len(filler) + len(six_entry) - 12, len(filler) + len(six_entry) + len(code), OVERLAY_AT - 12, 12)
    ]

    # Previous overlay's `end` (`limit`) stops scanning backward into it.
    assert overlays._table_start(
        archive_known, len(filler) + len(six_entry), OVERLAY_AT - len(filler) - len(six_entry),
        len(filler) + len(six_entry) + len(code), len(filler) + 12,
        [(0x00100000, 0x00150000)], overlays.RAM,
    ) == len(filler) + 12


def _iso(files: dict[str, bytes]) -> bytes:
    """The smallest ISO 9660 image the disc reader takes: a volume descriptor, a root directory, the files."""
    def both16(v):
        return struct.pack("<H", v) + struct.pack(">H", v)

    def both32(v):
        return struct.pack("<I", v) + struct.pack(">I", v)

    def record(name: bytes, lba: int, size: int, is_dir: bool) -> bytes:
        rec = bytes([0, 0]) + both32(lba) + both32(size) + bytes(7) + bytes([2 if is_dir else 0, 0, 0]) + both16(1) \
            + bytes([len(name)]) + name
        rec += bytes(len(rec) % 2)
        return bytes([len(rec)]) + rec[1:]

    lba = 19
    places = {}
    for name, data in files.items():
        places[name] = (lba, len(data))
        lba += -(-len(data) // 2048)
    root = record(b"\0", 18, 2048, True) + record(b"\1", 18, 2048, True)
    for name, (at, size) in places.items():
        root += record(f"{name};1".encode(), at, size, False)
    pvd = bytearray(2048)
    pvd[0:7] = b"\x01CD001\x01"
    pvd[156:156 + 34] = record(b"\0", 18, 2048, True)
    image = bytearray(16 * 2048) + pvd + bytearray(b"\xffCD001\x01".ljust(2048, b"\0")) + bytearray(root.ljust(2048, b"\0"))
    for name, data in files.items():
        image += data + bytes(-len(data) % 2048)
    return bytes(image)


def _raw(iso: bytes) -> bytes:
    """The same disc image with raw 2352-byte sectors (a .bin file): each sector has 24 bytes before its 2048 bytes
    of data (sync pattern and headers), and 280 bytes after them (error detection and correction). Here, the bytes
    before and after the data are zero: the reader does not read them."""
    return b"".join(bytes(24) + iso[at:at + 2048] + bytes(280) for at in range(0, len(iso), 2048))


class _ImageFile(io.BytesIO):
    """A disc image file for a test. A reader that continues to read after the end of the disc image fails the
    test. Without this limit, such a reader stops the test run, because its read never ends."""
    empty_reads = 0  # the reads that gave no bytes

    def read(self, size=-1):
        data = super().read(size)
        if not data:
            self.empty_reads += 1
            assert self.empty_reads < 1000, "the reader does not stop at the end of the disc image"
        return data


def test_a_file_that_goes_past_the_end_of_the_image_is_read_to_the_end_of_the_image():
    """A file entry of a disc can point past the end of the disc image (`_Disc.read` gives the cause). The reader
    gives the bytes that the disc image has. With raw sectors, the read of such a file never ended."""
    from decompnet.consoles.ps2 import disc

    last = bytes(range(256)) * 40  # 5 sectors
    image = _raw(_iso({"LAST.DAT": last}))[:-2 * 2352]  # the disc image has only the first 3 of them
    assert disc._Disc(_ImageFile(image)).find("LAST.DAT") == last[:3 * 2048]


def test_overlays_are_found_on_an_image_that_ends_before_its_last_file_ends():
    """The search for overlays reads the files of the disc. When a file entry points past the end of the disc image,
    the search completes, and it finds the code in the part of the file that the disc image has."""
    from decompnet.consoles.ps2 import disc

    filler = bytes(range(256)) * 512  # 128 KiB of other data: no code
    code = _overlay(OVERLAY_AT, 80)
    image = _raw(_iso({"SLUS_999.99": b"\x7fELF", "AREAS.DAT": filler + code + filler}))[:-8 * 2352]
    found = overlays.find(disc._Disc(_ImageFile(image)), "SLUS_999.99", (0x00100000, 0x00150000))
    assert [(name, at, data) for name, data, at, _ in found] == [("areas_20000", OVERLAY_AT, code)]


@needs_demo
def test_a_disc_with_an_overlay_imports_both(tmp_path, exe):
    from decompnet.app.engine import RomNetwork

    disc = _iso({"SYSTEM.CNF": b"BOOT2 = cdrom0:\\SLUS_999.99;1\r\n", "SLUS_999.99": exe,
                 "BATTLE.BIN": bytes(64) + _overlay(OVERLAY_AT + 0x40, 40), "MUSIC.VAB": bytes(range(256)) * 32})
    (tmp_path / "game.iso").write_bytes(disc)
    net = RomNetwork(tmp_path / "app.db", tmp_path)
    said = []
    slug = net.import_rom(tmp_path / "game.iso", confirmed=True, log=said.append)
    assert any("overlay on the disc: battle at 0x00400000" in s for s in said), said
    rows = net.store.all("SELECT name, vram FROM functions WHERE project_id=?", net.project_row(slug)["id"])
    in_overlay = [r for r in rows if OVERLAY_AT <= r["vram"] < OVERLAY_AT + 0x1000]
    assert len(in_overlay) == 40 and len(rows) > 40  # the program's functions and the overlay's


def test_parse_function_keeps_dlabel_func_with_instructions(tmp_path):
    """When another overlay has data at the same address, splat can emit a real function with `dlabel func_...`.
    parse_function keeps it when it contains real instructions instead of skipping ahead to an internal label."""
    asm = tmp_path / "func_80100AC8.s"
    asm.write_text(
        "nonmatching func_80100AC8, 0x10\n\n"
        "dlabel func_80100AC8\n"
        "    /* 10AC8 80100AC8 01000224 */  addiu      $v0, $zero, 0x1\n"
        "  jlabel .L80100ACC\n"
        "    /* 10ACC 80100ACC 0800E003 */  jr         $ra\n"
        "    /* 10AD0 80100AD0 00000000 */   nop\n"
        "endlabel func_80100AC8\n",
        encoding="utf-8",
    )
    fn = split.parse_function(asm, "ovl_area", big_endian=False)
    assert fn is not None
    assert (fn.name, fn.vram, fn.rom, fn.size, fn.piece) == ("func_80100AC8", 0x80100AC8, 0x10AC8, 12, False)
    assert fn.labels == {0x80100ACC}


def test_parse_function_drops_dlabel_data_with_jlabel(tmp_path):
    """A `dlabel` data file in nonmatchings containing a `jlabel` (either a non-func data symbol or `.word` lines)
    must be rejected so data blocks are never imported as functions."""
    data_file = tmp_path / "D_80102000.s"
    data_file.write_text(
        "dlabel D_80102000\n"
        "    /* 12000 80102000 12345678 */  .word 0x78563412\n"
        "  jlabel func_80102004\n"
        "    /* 12004 80102004 00000000 */  .word 0x00000000\n"
        "enddlabel D_80102000\n",
        encoding="utf-8",
    )
    assert split.parse_function(data_file, "ovl_area", big_endian=False) is None

    # Even if another overlay's function name collided with the data start, `.word` lines mark it as data.
    collided = tmp_path / "func_80102100.s"
    collided.write_text(
        "dlabel func_80102100\n"
        "    /* 12100 80102100 12345678 */  .word 0x78563412\n"
        "  jlabel func_80102104\n"
        "    /* 12104 80102104 00000000 */  .word 0x00000000\n"
        "enddlabel func_80102100\n",
        encoding="utf-8",
    )
    assert split.parse_function(collided, "ovl_area", big_endian=False) is None


@pytest.mark.parametrize("base", [0x80040000, 0x00100000])
def test_merge_switch_cases_keeps_whole_functions_listed_in_another_table(base):
    """Whole functions listed in another function's jump table must stay separate (never merged into a plain
    function or a switch function before them), even when the tables sit back-to-back or non-pointer words
    exceed a low load address, while a function's own switch and nested-switch cases still merge."""
    rom_base = 0x1000
    offset = rom_base - base

    def make_fn(name: str, vram: int, ops: list[str], piece: bool = False) -> split.RomFunction:
        lines = [split.AsmLine(vram + offset + 4 * i, vram + 4 * i, JR_RA if i == len(ops) - 1 else NOP,
                               "jr" if i == len(ops) - 1 else "lui", op) for i, op in enumerate(ops)]
        return split.RomFunction(name, vram, vram + offset, "main", lines, Path(f"{name}.s"), piece=piece)

    # Contiguous functions: plain -> w1, w2, w3 -> sw_head + sw_case1 (nested switch) + sw_case2 -> w4, w5, w6 -> disp
    t_sw = base              # 2 entries: sw_head's switch table
    t_funcs = base + 0x08    # 6 entries: dispatcher's table of whole functions, immediately after t_sw (no gap!)
    t_nested = base + 0x20   # 1 entry: sw_case1's nested switch table, followed by a float word then w4's address
    code = base + 0x40
    v_plain = code
    v_w1, v_w2, v_w3 = code + 0x10, code + 0x20, code + 0x30
    v_sw, v_c1, v_c2 = code + 0x40, code + 0x50, code + 0x60
    v_w4, v_w5, v_w6 = code + 0x70, code + 0x80, code + 0x90
    v_disp = code + 0xA0

    image = bytearray(rom_base + 0x200)
    struct.pack_into("<2I", image, t_sw + offset, v_sw + 8, v_c1)
    struct.pack_into("<6I", image, t_funcs + offset, v_w1, v_w2, v_w3, v_w4, v_w5, v_w6)
    # 0x3F800000 (1.0f) is > 0x00100000 and 4-byte aligned, followed by v_w4: must stop at the float word.
    struct.pack_into("<3I", image, t_nested + offset, v_c2, 0x3F800000, v_w4)

    data = [
        split.DataSymbol(f"jtbl_{t_sw:08X}", t_sw, t_sw + offset, 8, "jtbl"),
        split.DataSymbol(f"jtbl_{t_funcs:08X}", t_funcs, t_funcs + offset, 24, "jtbl"),
        split.DataSymbol(f"jtbl_{t_nested:08X}", t_nested, t_nested + offset, 4, "jtbl"),
    ]
    funcs = [
        make_fn("fn_plain", v_plain, ["$zero", "", "", "$ra"]),
        make_fn("fn_w1", v_w1, ["", "", "", "$ra"]),
        make_fn("fn_w2", v_w2, ["", "", "", "$ra"]),
        make_fn("fn_w3", v_w3, ["", "", "", "$ra"]),
        make_fn("fn_switch", v_sw, [f"$v0, %hi(jtbl_{t_sw:08X})", f"$v0, %lo(jtbl_{t_sw:08X})($v0)", "", "$ra"]),
        make_fn("fn_case1", v_c1, [f"$v0, %hi(jtbl_{t_nested:08X})", f"$v0, %lo(jtbl_{t_nested:08X})($v0)", "", "$ra"],
                piece=True),
        make_fn("fn_case2", v_c2, ["", "", "", "$ra"], piece=True),
        make_fn("fn_w4", v_w4, ["", "", "", "$ra"]),
        make_fn("fn_w5", v_w5, ["", "", "", "$ra"]),
        make_fn("fn_w6", v_w6, ["", "", "", "$ra"]),
        make_fn("fn_dispatch", v_disp, [f"$v0, %hi(jtbl_{t_funcs:08X})", f"$v0, %lo(jtbl_{t_funcs:08X})($v0)", "", "$ra"]),
    ]

    merged = split.merge_switch_cases(funcs, data, bytes(image), big_endian=False)
    assert [(f.name, f.vram, f.size) for f in merged] == [
        ("fn_plain", v_plain, 0x10),
        ("fn_w1", v_w1, 0x10),
        ("fn_w2", v_w2, 0x10),
        ("fn_w3", v_w3, 0x10),
        ("fn_switch", v_sw, 0x30),
        ("fn_w4", v_w4, 0x10),
        ("fn_w5", v_w5, 0x10),
        ("fn_w6", v_w6, 0x10),
        ("fn_dispatch", v_disp, 0x10),
    ]
    sw = next(f for f in merged if f.name == "fn_switch")
    assert {v_c1, v_c2} <= sw.labels


def test_merge_switch_cases_reads_cut_overlay_table_and_skips_unimported_table():
    """An overlay's own switch table reads past a cut left by another overlay's label, while a reference to an
    unimported table (absent from that overlay's data symbols) never reads into a neighboring segment."""
    vram_tbl, vram_code = 0x80040000, 0x80040020
    # Put ovl_b at ROM 0x200 and ovl_c at ROM 0x400; place vram_code+0x10 at 0x3E0 (before ovl_c's code)
    # where `vram_tbl + offset_c` would point if ovl_c's unimported table were read unchecked.
    off_b = 0x200 - vram_tbl
    off_c = 0x400 - vram_code
    image = bytearray(0x600)
    # ovl_b's 4-entry table at vram_tbl..vram_tbl+0x10, cut in half at vram_tbl+0x08 by another overlay's label
    struct.pack_into("<4I", image, vram_tbl + off_b, vram_code + 8, vram_code + 0x10, vram_code + 0x20, vram_code + 0x30)
    # Bytes at vram_tbl + off_c (= 0x3E0) intentionally equal vram_code + 0x10 to catch unchecked reads.
    struct.pack_into("<I", image, vram_tbl + off_c, vram_code + 0x10)

    def make_fn(seg: str, name: str, vram: int, off: int, ops: list[str], piece: bool = False) -> split.RomFunction:
        lines = [split.AsmLine(vram + off + 4 * i, vram + 4 * i, NOP, "lui", op) for i, op in enumerate(ops)]
        return split.RomFunction(name, vram, vram + off, seg, lines, Path(f"{name}.s"), piece=piece)

    data = [
        split.DataSymbol(f"jtbl_{vram_tbl:08X}", vram_tbl, vram_tbl + off_b, 8, "jtbl"),
        split.DataSymbol(f"jtbl_{vram_tbl + 8:08X}", vram_tbl + 8, vram_tbl + 8 + off_b, 8, "jtbl"),
    ]
    funcs = [
        make_fn("ovl_b", "b_sw", vram_code, off_b, [f"$v0, %hi(jtbl_{vram_tbl:08X})", "", "", ""]),
        make_fn("ovl_b", "b_c1", vram_code + 0x10, off_b, ["", "", "", ""], piece=True),
        make_fn("ovl_b", "b_c2", vram_code + 0x20, off_b, ["", "", "", ""], piece=True),
        make_fn("ovl_b", "b_c3", vram_code + 0x30, off_b, ["", "", "", ""], piece=True),
        make_fn("ovl_c", "c_head", vram_code, off_c, [f"$v0, %hi(jtbl_{vram_tbl:08X})", "", "", ""]),
        make_fn("ovl_c", "c_next", vram_code + 0x10, off_c, ["", "", "", ""]),
    ]

    merged = split.merge_switch_cases(funcs, data, bytes(image), big_endian=False)
    assert [(f.segment, f.name, f.vram, f.size) for f in merged] == [
        ("ovl_b", "b_sw", vram_code, 0x40),
        ("ovl_c", "c_head", vram_code, 0x10),
        ("ovl_c", "c_next", vram_code + 0x10, 0x10),
    ]
