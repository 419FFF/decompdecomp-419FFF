"""PlayStation (consoles/ps1/): its program and discs, what's set aside as assembly, and Demo Quest PS1
(projects/demo-ps1) decompiled whole.

The demo is the Demo Quest game built the way PSY-Q-era games were: GCC 2.7.2 at -O2 -G8, its assembly through
maspsx (Sony's ASPSX) and GNU as. The program carries no symbols, so the last test does what an agent does: name the
addresses, declare the game's types, then write each function. Every one of them must match byte for byte.
"""

import json
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from decompnet import consoles, toolchains
from decompnet.consoles.ps1 import exe
from decompnet.rom import RomError

from .test_overlays import _iso, _overlay

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "projects" / "demo-ps1"
GAME = ROOT / "projects" / "demo-n64" / "original"
PS1 = consoles.get("ps")
LOAD = 0x80010000
OVERLAY_AT = 0x80100000  # above the program, where a game would load one


def _exe(body: bytes = bytes(4096), load: int = LOAD, marker: bytes = b"Sony Computer Entertainment Inc. for Europe area") -> bytes:
    header = bytearray(exe.HEADER)
    header[:8] = exe.MAGIC
    struct.pack_into("<4I", header, exe.HEADER_FIELDS, load, 0, load, len(body))
    header[0x4C:0x4C + len(marker)] = marker
    return bytes(header) + body


def test_a_program_says_where_it_loads_and_its_disc_names_it():
    program, info = exe.read_exe(_exe() + b"padding after the program", "SLES_123.45")
    assert len(program) == exe.HEADER + 4096 and info["load"] == LOAD
    assert (info["title"], info["region"]) == ("SLES-12345", "Europe")
    assert exe.read_exe(_exe())[1]["region"] == "Europe"  # no name: the header's own words
    with pytest.raises(RomError, match="header"):
        exe.read_exe(_exe(load=0x00100000))  # not in its RAM: a PS2 address


def test_a_ps1_disc_is_the_ps1s_and_a_ps2_disc_the_ps2s(tmp_path):
    ps1 = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\SLUS_000.01;1\r\nTCB = 4\r\n", "SLUS_000.01": _exe()})
    ps2 = _iso({"SYSTEM.CNF": b"BOOT2 = cdrom0:\\SLUS_200.00;1\r\n", "SLUS_200.00": b"\x7fELF"})
    no_cnf = _iso({"PSX.EXE": _exe()})
    assert consoles.identify(ps1) is PS1 and consoles.identify(no_cnf) is PS1
    assert consoles.identify(ps2) is consoles.get("ps2")
    (tmp_path / "game.bin").write_bytes(ps1)  # read in place, as a disc of 700 MB is
    assert consoles.identify(tmp_path / "game.bin") is PS1
    picked = PS1.read_game(tmp_path / "game.bin")
    assert picked.info["game_code"] == "SLUS-00001" and picked.data[:8] == exe.MAGIC
    assert consoles.identify(_exe()) is PS1


def test_an_overlay_on_the_disc_is_placed_in_the_ps1s_ram():
    disc = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\MAIN.EXE;1\r\n", "MAIN.EXE": _exe(),
                 "BATTLE.BIN": bytes(64) + _overlay(OVERLAY_AT + 0x40, 40), "MUSIC.VAB": bytes(range(256)) * 32})
    picked = PS1.read_game(disc)
    assert [(name, at) for name, _, at, _ in picked.overlays] == [("battle", OVERLAY_AT)]


def test_a_loader_on_the_disc_leads_to_the_program_it_loads():
    """A disc can boot a loader (a logo, then `cdrom:\\GAME\\MAIN.EXE`): its own code is a few functions, and the
    game is the program it loads. That one is imported, named as the disc boots it."""
    loader = _exe(b"cdrom:\\GAME.EXE;1\0".ljust(4096, b"\0"))
    game = _exe(bytes(range(256)) * 64)
    disc = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\SLES_123.45;1\r\n", "SLES_123.45": loader, "GAME.EXE": game})
    picked = PS1.read_game(disc)
    assert picked.data == game and picked.info["program"] == "GAME.EXE"
    assert picked.info["game_code"] == "SLES-12345"
    plain = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\SLES_123.45;1\r\n", "SLES_123.45": game})
    assert PS1.read_game(plain).data == game and "program" not in PS1.read_game(plain).info


def _code_bytes(size: int) -> bytes:
    """Fake PS1 code of roughly `size` bytes with valid frame and return marks every 28 bytes."""
    function = struct.pack("<7I", 0x27BDFFE0, 0xAFBF0018, 0x0C000000, 0x00000000, 0x8FBF0018, 0x03E00008, 0x27BD0020)
    return function * (size // len(function))


def test_a_full_game_referencing_a_demo_is_not_replaced():
    """A full PS1 game whose boot program mentions a bonus demo .EXE with less than twice its code must stay on the
    boot program instead of switching to the demo."""
    boot = _exe(_code_bytes(0x14000) + b"cdrom:\\BONUS\\DEMO.EXE;1\0")
    smaller_demo = _exe(_code_bytes(0x11000))
    larger_demo = _exe(_code_bytes(0x20000))  # bigger than the game, but still under 2x its code
    for demo_exe in (smaller_demo, larger_demo):
        disc = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\SLUS_123.45;1\r\n", "SLUS_123.45": boot,
                     "DEMO.EXE": demo_exe})
        picked = PS1.read_game(disc)
        assert picked.data == boot and "program" not in picked.info


def test_a_large_loader_leads_to_a_game_with_twice_its_code():
    """A loader whose code is over 64 KiB still leads to the game when the game has at least twice as much code."""
    loader = _exe(_code_bytes(0x14000) + b"cdrom:\\GAME.EXE;1\0")
    game = _exe(_code_bytes(0x2C000))
    disc = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\SLUS_123.45;1\r\n", "SLUS_123.45": loader, "GAME.EXE": game})
    picked = PS1.read_game(disc)
    assert picked.data == game and picked.info["program"] == "GAME.EXE"


def test_a_large_intro_exe_does_not_hide_the_real_game():
    """When a loader names both a huge data-heavy intro .EXE and the real game .EXE, filtering each candidate first
    keeps the game instead of stopping at the intro."""
    picture = struct.pack("<3I", 0x80008000, 0x6F726463, 0x10101010) * 16000  # ~192 KiB of non-code pixels
    loader = _exe(_code_bytes(0x4000) + b"cdrom:\\INTRO.EXE;1\0cdrom:\\GAME.EXE;1\0")
    intro = _exe(picture + _code_bytes(0x2000))  # largest file, but less code than the loader
    game = _exe(_code_bytes(0x18000))  # smaller file than intro, >= 2x the loader's code
    assert len(intro) > len(game)
    disc = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\SLUS_123.45;1\r\n", "SLUS_123.45": loader,
                 "INTRO.EXE": intro, "GAME.EXE": game})
    picked = PS1.read_game(disc)
    assert picked.data == game and picked.info["program"] == "GAME.EXE"


def test_a_splash_loader_with_a_big_picture_leads_to_the_game():
    """A splash-screen loader can be bigger overall than the game it boots because of its picture, but its own code
    is tiny compared to the game's."""
    picture = struct.pack("<3I", 0x80008000, 0x6F726463, 0x10101010) * 16000  # ~192 KiB of non-code pixels
    loader = _exe(picture + _code_bytes(0x4000) + b"cdrom:\\GAME.EXE;1\0")
    game = _exe(_code_bytes(0x18000))  # smaller total than the splash loader, far more code
    assert len(loader) > len(game)
    disc = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\SLUS_123.45;1\r\n", "SLUS_123.45": loader, "GAME.EXE": game})
    picked = PS1.read_game(disc)
    assert picked.data == game and picked.info["program"] == "GAME.EXE"


def _switch_overlay(ovl_addr: int, targets: list[int], cases: list[list[int]],
                    after_funcs: list[list[int]] = ()) -> tuple[bytes, int]:
    """Minimal little-endian overlay with a leading .rodata jump table and a switch function referencing it."""
    table = struct.pack(f"<{len(targets)}I", *targets)
    hi = (ovl_addr + 0x8000) >> 16
    lo = ovl_addr & 0xFFFF
    if lo >= 0x8000:
        lo -= 0x10000
    words = [
        0x3C020000 | hi,             # lui v0, %hi(ovl_addr)
        0x00041880,                  # sll v1, a0, 2
        0x00431021,                  # addu v0, v0, v1
        0x8C420000 | (lo & 0xFFFF),  # lw v0, %lo(ovl_addr)(v0)
        0x00000000,                  # nop
        0x00400008,                  # jr v0
        0x00000000,                  # nop
    ]
    for case in cases:
        words += case
    for fn in after_funcs:
        words += fn
    return table + struct.pack(f"<{len(words)}I", *words), len(table)


@pytest.mark.parametrize("ovl_addr,in_padding", [
    (0x80040000, False),  # clear of the main program: verifies cross-overlay jlabel restoration & case merging
    (0x80020000, True),   # inside main's trailing zero padding: verifies _trim_padding keeps jtbl_ symbols
])
def test_splat_two_overlays_at_one_address_with_jump_tables(tmp_path, ovl_addr, in_padding):
    """Real splat split of two PS1 overlays sharing one address, each with a leading jump table."""
    from decompnet.rom import Picked, split

    main_code = _overlay(LOAD, 12)
    main_exe = _exe(main_code.ljust(0x20000, b"\0"), load=LOAD)  # padded to 0x80030000
    (tmp_path / "game.exe").write_bytes(main_exe)

    code_at = ovl_addr + 0x10
    case_addrs = [code_at + 0x1C + 12 * i for i in range(4)]
    case_blocks = [[0x24020000 | i, 0x03E00008, 0] for i in range(4)]
    standalone = [0x27BDFFE8, 0xAFBF0014, 0x0C000000 | ((LOAD >> 2) & 0x03FFFFFF), 0,
                  0x8FBF0014, 0x27BD0018, 0x03E00008, 0]
    # Overlay A's 4th table entry targets case_addrs[3], where overlay B puts a separate standalone function.
    ovl_a, off_a = _switch_overlay(ovl_addr, case_addrs, case_blocks)
    ovl_b, off_b = _switch_overlay(ovl_addr, [*case_addrs[:3], case_addrs[0]], case_blocks[:3], [standalone])

    picked = Picked("ps", main_exe, "game.exe", {}, False, overlays=[
        ("a", ovl_a, ovl_addr, off_a, [(0, "rodata"), (off_a, "c")]),
        ("b", ovl_b, ovl_addr, off_b, [(0, "rodata"), (off_b, "c")]),
    ])
    res = split.split_rom(tmp_path, "game.exe", PS1, picked, log=lambda *_: None)

    jtbls = [s for s in res.data if s.vram == ovl_addr]
    assert [(s.name, s.kind, s.size) for s in jtbls] == [
        (f"jtbl_{ovl_addr:08X}", "jtbl", 16),
        (f"jtbl_{ovl_addr:08X}", "jtbl", 16),
    ]
    ovl_a_fns = [(f.vram, f.size, f.piece) for f in res.functions if f.segment == "ovl_a"]
    ovl_b_fns = [(f.vram, f.size, f.piece) for f in res.functions if f.segment == "ovl_b"]
    assert ovl_a_fns == [(code_at, 0x4C, False)]
    assert ovl_b_fns == [(code_at, 0x40, False), (case_addrs[3], 0x20, False)]
    if in_padding:
        main_seg = next(s for s in res.segments if s.name == "main")
        assert main_seg.vram + (main_seg.rom_end - main_seg.rom_start) < ovl_addr


def test_splat_two_overlays_at_one_address_with_different_table_lengths(tmp_path):
    """When two overlays at one code address have jump tables of different lengths (6 and 8 returning cases), the
    shorter overlay's table label cuts the longer table into two jtbl symbols; merge_switch_cases must still merge
    all 8 cases into the full 124-byte function instead of dropping the tail after the cut."""
    from decompnet.rom import Picked, split

    main_code = _overlay(LOAD, 12)
    main_exe = _exe(main_code.ljust(0x20000, b"\0"), load=LOAD)
    (tmp_path / "game.exe").write_bytes(main_exe)

    code_at = 0x80040020
    cases_a = [code_at + 0x1C + 12 * i for i in range(6)]
    blocks_a = [[0x24020000 | i, 0x03E00008, 0] for i in range(6)]
    ovl_a, off_a = _switch_overlay(code_at - 4 * 6, cases_a, blocks_a)

    cases_b = [code_at + 0x1C + 12 * i for i in range(8)]
    blocks_b = [[0x24020000 | i, 0x03E00008, 0] for i in range(8)]
    ovl_b, off_b = _switch_overlay(code_at - 4 * 8, cases_b, blocks_b)

    picked = Picked("ps", main_exe, "game.exe", {}, False, overlays=[
        ("a", ovl_a, code_at - 4 * 6, off_a, [(0, "rodata"), (off_a, "c")]),
        ("b", ovl_b, code_at - 4 * 8, off_b, [(0, "rodata"), (off_b, "c")]),
    ])
    res = split.split_rom(tmp_path, "game.exe", PS1, picked, log=lambda *_: None)

    # Confirm splat actually split overlay B's 8-entry table at overlay A's label.
    b_seg = next(s for s in res.segments if s.name == "ovl_b")
    b_tables = [s for s in res.data if s.kind == "jtbl" and s.rom is not None and b_seg.rom_start <= s.rom < b_seg.rom_end]
    assert [(s.name, s.size) for s in b_tables] == [(f"jtbl_{code_at - 32:08X}", 8), (f"jtbl_{code_at - 24:08X}", 24)]

    ovl_a_fns = [(f.vram, f.size, f.piece) for f in res.functions if f.segment == "ovl_a"]
    ovl_b_fns = [(f.vram, f.size, f.piece) for f in res.functions if f.segment == "ovl_b"]
    assert ovl_a_fns == [(code_at, 100, False)]
    assert ovl_b_fns == [(code_at, 124, False)]


def test_splat_jump_table_listing_whole_functions_keeps_them_separate(tmp_path):
    """Real splat split where one function's jump table lists several whole functions placed one after another:
    they must not be merged into the function before them, including when that preceding function has its own
    switch (and adjacent jump table)."""
    from decompnet.rom import Picked, split

    main_code = _overlay(LOAD, 12)
    main_exe = _exe(main_code.ljust(0x20000, b"\0"), load=LOAD)
    (tmp_path / "game.exe").write_bytes(main_exe)

    ovl_addr = 0x80040000

    def _switch_head(tbl: int) -> list[int]:
        hi = (tbl + 0x8000) >> 16
        lo = tbl & 0xFFFF
        return [
            0x3C020000 | hi,             # lui v0, %hi(tbl)
            0x00041880,                  # sll v1, a0, 2
            0x00431021,                  # addu v0, v0, v1
            0x8C420000 | (lo & 0xFFFF),  # lw v0, %lo(tbl)(v0)
            0x00000000,                  # nop
            0x00400008,                  # jr v0
            0x00000000,                  # nop
        ]

    def _whole_func(tag: int) -> list[int]:
        return [
            0x27BDFFE8,                  # addiu sp, sp, -0x18
            0xAFBF0014,                  # sw ra, 0x14(sp)
            0x0C000000 | ((LOAD >> 2) & 0x03FFFFFF),  # jal LOAD
            0x24040000 | tag,            # addiu a0, zero, tag
            0x8FBF0014,                  # lw ra, 0x14(sp)
            0x27BD0018,                  # addiu sp, sp, 0x18
            0x03E00008,                  # jr ra
            0x00000000,                  # nop
        ]

    # Code layout: fn_plain -> w0, w1, w2 -> fn_switch (head + 3 returning cases) -> w3, w4, w5 -> dispatcher
    # Followed by a data subsegment holding fn_switch's table and dispatcher's table back-to-back (as PS1 games do:
    # tables in data keep their targets as real glabel functions while still emitting jtbl_ symbols).
    fn_size = 32
    v_plain = ovl_addr
    v_first = [v_plain + fn_size * (i + 1) for i in range(3)]
    v_switch = v_first[-1] + fn_size
    case_addrs = [v_switch + 28 + 12 * i for i in range(3)]
    switch_size = 28 + 12 * 3  # 64 bytes
    v_second = [v_switch + switch_size + fn_size * i for i in range(3)]
    v_disp = v_second[-1] + fn_size
    data_at = v_disp + 28
    t_sw = data_at            # 3 entries (12 bytes): fn_switch's own switch table
    t_funcs = data_at + 12    # 6 entries (24 bytes): dispatcher's table of whole functions, immediately after t_sw

    code_words = (
        _whole_func(0)
        + _whole_func(1) + _whole_func(2) + _whole_func(3)
        + _switch_head(t_sw)
        + [w for i in range(3) for w in (0x24020000 | i, 0x03E00008, 0)]
        + _whole_func(4) + _whole_func(5) + _whole_func(6)
        + _switch_head(t_funcs)
    )
    code_bytes = struct.pack(f"<{len(code_words)}I", *code_words)
    data_bytes = struct.pack("<3I", *case_addrs) + struct.pack("<6I", *v_first, *v_second)
    ovl = code_bytes + data_bytes
    picked = Picked("ps", main_exe, "game.exe", {}, False, overlays=[
        ("dispatch", ovl, ovl_addr, 0, [(0, "c"), (len(code_bytes), "data")]),
    ])
    res = split.split_rom(tmp_path, "game.exe", PS1, picked, log=lambda *_: None)

    ovl_seg = next(s for s in res.segments if s.name == "ovl_dispatch")
    jtbls = sorted((s.vram, s.size) for s in res.data
                   if s.kind == "jtbl" and s.rom is not None and ovl_seg.rom_start <= s.rom < ovl_seg.rom_end)
    assert jtbls == [(t_sw, 12), (t_funcs, 24)]

    ovl_fns = [(f.vram, f.size, f.piece) for f in res.functions if f.segment == "ovl_dispatch"]
    assert ovl_fns == [
        (v_plain, fn_size, False),
        *((v, fn_size, False) for v in v_first),
        (v_switch, switch_size, False),
        *((v, fn_size, False) for v in v_second),
        (v_disp, 28, False),
    ]


def test_an_overlay_in_the_programs_trailing_zero_padding_is_kept():
    """A PS-X EXE can end with zero padding running past the start of an overlay's load address. Leaving trailing
    zeros out of the occupied range keeps that overlay while still rejecting one that overlaps non-zero bytes."""
    # Last non-zero byte sits at load + 0x1001; 4-byte alignment rounds occupied end up to load + 0x1004.
    used_body = bytearray(0x1002)
    used_body[0x1001] = 1
    body = bytes(used_body).ljust(0x10000, b"\0")
    main_exe = _exe(body, load=0x80010000)  # occupied up to 0x80011004, zero-padded to 0x80020000
    pad_overlay = _overlay(0x8001F000, 40)  # starts inside the trailing zero padding
    overlap_overlay = _overlay(0x80011000, 40)  # overlaps the last non-zero 4-byte word
    filler = bytes(range(256)) * 512
    disc = _iso({"SYSTEM.CNF": b"BOOT = cdrom:\\MAIN.EXE;1\r\n", "MAIN.EXE": main_exe,
                 "AREAS.DAT": filler + pad_overlay + filler + overlap_overlay + filler})
    picked = PS1.read_game(disc)
    assert [(o[0], o[2]) for o in picked.overlays] == [(f"areas_{len(filler):x}", 0x8001F000)]


def test_the_code_is_found_where_its_returns_and_frames_are(tmp_path):
    """splat takes the first run of 33 varied instructions it can read for the start of the code: on a program that
    is mostly a picture (16-bit pixels read as loads) it put the code in the picture, and found one function. When
    its guess doesn't hold the entry point, .text is the clusters of returns, frames and BIOS stubs."""
    from decompnet.consoles.ps1 import _place_text

    words = lambda *ws: b"".join(w.to_bytes(4, "little") for w in ws)  # noqa: E731
    picture = words(0x80008000, 0x6F726463, 0x10101010) * 400  # pixels, and a stray frame-like word or none
    function = words(0x27BDFFE0, 0xAFBF0018, 0x0C000000, 0x00000000, 0x8FBF0018, 0x03E00008, 0x27BD0020)
    code = function * 8 + words(0x240A00A0, 0x01400008, 0x24090039)  # functions, then a BIOS stub
    body = picture + code + words(0x80060028, 0x80062AA8) * 8  # and a jump table
    program = bytearray(_exe(body))
    lo = exe.HEADER + len(picture)
    struct.pack_into("<I", program, exe.HEADER_FIELDS, LOAD + len(picture) + 4 * 7)  # the entry: the 2nd function
    assert exe.text_range(bytes(program)) == (lo, lo + len(code))
    config = tmp_path / "game.yaml"
    config.write_text("segments:\n- {name: header, type: header, start: 0}\n"
                      "- name: main\n  type: code\n  start: 0x800\n  vram: 0x80010000\n  subsegments:\n"
                      "  - [0x800, rodata, '800']\n  - [0x900, c, main]\n  - [0xA00, data, A00]\n"
                      f"- [{len(program):#x}]\n")
    _place_text(config, bytes(program), log=lambda *_: None)
    import yaml

    subs = yaml.safe_load(config.read_text())["segments"][1]["subsegments"]
    assert subs == [[0x800, "rodata", "800"], [lo, "c", "main"], [lo + len(code), "rodata", f"{lo + len(code):X}"]]
    _place_text(config, bytes(program), log=lambda *_: None)  # a guess that holds the entry point stays
    assert yaml.safe_load(config.read_text())["segments"][1]["subsegments"] == subs


def test_bios_calls_and_the_gte_are_set_aside_as_assembly():
    def code(*words):
        return struct.pack(f"<{len(words)}I", *words)

    puts = code(0x240A00B0, 0x01400008, 0x2409003F, 0)  # li t2, 0xB0; jr t2; li t1, 0x3F (puts)
    assert "BIOS" in PS1.asm_reason(puts)
    gte = code(0x4A180001, 0x03E00008, 0)  # RTPS; jr ra; nop
    assert "GTE" in PS1.asm_reason(gte)
    plain = code(0x00851021, 0x03E00008, 0)  # addu v0, a0, a1; jr ra; nop
    assert PS1.asm_reason(plain) is None


# ------------------------------------------------------------------------------------------------- the demo

needs_demo = pytest.mark.skipif(any(toolchains.installed(t) is None for t in PS1.demo_tools)
                                or not (ROOT / "projects" / "zlib-n64" / "original").exists(),
                                reason="needs gcc-2.7.2-psx, maspsx, binutils-mips and zlib to build the PS1 demo")
FUNCTIONS = ["clamp_s32", "abs_s32", "player_take_damage", "rng_next", "count_alive_entities", "entity_update_physics",
             "entity_default_hp", "entity_spawn", "add_score", "lerp", "checksum_save", "entity_collides", "game_tick"]
GLOBALS = ["g_player", "g_entities", "g_score", "g_frame_count", "g_rng_state"]
SOFT_FLOAT = ["__subsf3", "__mulsf3", "__addsf3"]


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    from decompnet.app.engine import RomNetwork

    key = DEMO / "build" / "demo.json"
    if not key.exists():
        subprocess.run([sys.executable, str(DEMO / "build.py")], check=True)
    built = json.loads(key.read_text())
    work = tmp_path_factory.mktemp("ps1")
    net = RomNetwork(work / "app.db", work)
    slug = net.import_rom(DEMO / "build" / built["game"], confirmed=True, log=lambda *_: None)
    return net, slug, built["symbols"]


@needs_demo
@pytest.mark.parametrize("toolchain", [compiler.id for compiler in PS1.compilers])
def test_every_ps1_compiler_compiles_and_is_judged(demo, toolchain):
    """Each compiler the console lists builds a demo function through the app's compile path, and the judge scores
    it: a PS1 game can have been built with any of them, so none may be listed without a working toolchain."""
    if toolchains.installed(toolchain) is None:
        pytest.skip(f"needs {toolchain}")
    from decompnet.forks import csource

    net, slug, symbols = demo
    address = symbols["clamp_s32"]
    pid = net.project_row(slug)["id"]
    row = net.store.one("SELECT name FROM functions WHERE project_id=? AND vram=?", pid, address)
    assert row is not None, "the demo's clamp_s32 isn't a function at its symbol's address"
    source = csource.get((GAME / "game.c").read_text(), "clamp_s32").replace("clamp_s32(", f"{row['name']}(", 1)
    agent, _ = net.local_agent(f"compiler-{toolchain}")
    said = net.try_compiler(agent, slug, row["name"], toolchain, source=source)
    assert "doesn't compile" not in said, said
    assert "MATCHES" in said or "not a match" in said, said


def test_the_earliest_ps1_compiler_assembles_its_division_check(tmp_path):
    """ASPSX 2.08's division check is `tge`, a MIPS II instruction: the compiler's assembler must accept it, or a
    game built with GCC 2.5.7 can't compile any C that divides."""
    if toolchains.installed("gcc-2.5.7-psx") is None:
        pytest.skip("needs gcc-2.5.7-psx")
    from decompnet.compiler import compile_source
    from decompnet.project import compiler_config

    cfg = compiler_config(tmp_path, {"compiler": {"toolchain": "gcc-2.5.7-psx"}})
    result = compile_source(cfg, "", "int divide(int a, int b) { return a / b; }\n")
    assert result.ok, result.log


@needs_demo
def test_the_demo_imports_with_gp_and_its_compiler(demo):
    net, slug, _ = demo
    ov = net.overview(slug)
    assert ov["platform"] == "ps" and ov["compiler"]["toolchain"] == "gcc-2.7.2-psx" and ov["functions"] > 60
    assert "-G8" in ov["compiler"]["flags"]
    assert "WITHOUT" in net.get_context(slug)  # the $gp-relative globals advice


@needs_demo
def test_every_game_function_matches(demo):
    from decompnet.forks import csource

    net, slug, syms = demo
    agent, _ = net.local_agent("ps1-agent")
    header = (GAME / "game.h").read_text()
    header = "\n".join(line for line in header.splitlines() if not line.startswith("#include")
                       and not re.match(r"typedef \w+( \w+)? [su]\d+;|typedef \w+ f\d+;", line))
    header = re.sub(r"^extern (s32|u32) (g_\w+);", r"\1 \2;", header, flags=re.M)  # small globals: no extern
    assert net.edit_context(agent, slug, "", header, "the game's types").startswith("✅")
    table = net.symbols(net.project_row(slug)["id"])
    for name in FUNCTIONS + GLOBALS + SOFT_FLOAT:
        current, offset = table.name_at(syms[name])
        if offset:  # inside a bigger data symbol (globals next to each other): name the address itself
            current = f"D_{syms[name]:08X}"
        if current != name:
            net.rename_symbol(agent, slug, current, name)
            table = net.symbols(net.project_row(slug)["id"])
    source = (GAME / "game.c").read_text()
    scores = {name: net.attempt(agent, name, csource.get(source, name), slug)["score"] for name in FUNCTIONS}
    assert all(score == 0 for score in scores.values()), scores
