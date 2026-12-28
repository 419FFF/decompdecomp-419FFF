"""m2c's pointer arithmetic, which is in bytes, turned into C's (bytesteps.py)."""

import pytest

from decompnet.bytesteps import in_elements


def _body(lines: str, before: str = "", params: str = "s32 arg0") -> str:
    made = in_elements(f"{before}\nvoid f({params}) {{\n{lines}\n}}\n", "f")
    return made[made.index("{\n") + 2:made.rindex("\n}")]


@pytest.mark.parametrize("declared, step, wanted", [
    ("s32 *p", "p += 4;", "p += 1;"), ("s16 *p", "p -= 0x40;", "p -= 0x20;"), ("s32 **p", "p += 8;", "p += 2;"),
    ("f64 *p", "p += 4;", "p = (f64 *)((s8 *)p + (4));"), ("s32 *p", "p += arg0 * 4;", "p = (s32 *)((s8 *)p + (arg0 * 4));"),
    ("s8 *p", "p += 4;", "p += 4;"), ("void *p", "p += 4;", "p += 4;"), ("s32 p", "p += 4;", "p += 4;")])
def test_a_step(declared, step, wanted):
    assert _body(f"    {declared};\n    {step}") == f"    {declared};\n    {wanted}"


def test_a_table_is_read_at_its_offset_in_bytes():
    table = "extern M2C_UNK D_1;"
    assert _body("    *((arg0 * 4) + &D_1) = arg0;", table) == "    *(M2C_UNK *)((arg0 * 4) + (s8 *)&D_1) = arg0;"
    assert _body("    return *(arg0 + &D_1);", table) == "    return *(M2C_UNK *)(arg0 + (s8 *)&D_1);"
    assert _body("    g(&D_1 + 8, &D_1);", table) == "    g((s8 *)&D_1 + 8, &D_1);"
    assert _body("    g(D_2 + 8);", "extern u8 D_2[];") == "    g(D_2 + 8);"
    assert _body("    g(D_2 + 8);", "extern u16 D_2[4];") == "    g((s8 *)D_2 + 8);"


def test_what_adds_nothing_to_a_pointer_stays():
    for line in ("*p = 0;", "arg0 = *p + 4;", "arg0 = p[1] + 4;", "p = q;", "arg0 = arg0 * 4;", "M2C_FIELD(p, s8 *, 0x278) = 0;",
                 "arg0 += 4;", "g(p, 4);"):
        assert _body(f"    s32 *p;\n    {line}") == f"    s32 *p;\n    {line}"
    assert in_elements("s32 *p; p += 4;", "f") == "s32 *p; p += 4;"  # (no such function in it)


def test_parameters_are_pointers_too():
    assert _body("    arg1 += 4;", params="s32 arg0, f32 *arg1") == "    arg1 += 1;"
