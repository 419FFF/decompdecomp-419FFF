"""m2c's drafts made to compile (looser.py)."""

from decompnet import looser

ASM = "addiu $29, $29, -0x60\nsd $31, 0x50($29)\nsw $4, 0x40($29)\n"


def test_the_stacks_places_passed_by_address_are_buffers_up_to_the_next():
    draft = ("void f(s32 arg0) {\n    M2C_UNK sp20;\n    s32 sp40;\n\n    sp40 = arg0;\n    g(&sp40, sp);\n"
             "    h(sp, &sp20);\n}\n")
    assert looser.buffers(draft, "f", ASM) == (
        "void f(s32 arg0) {\n    s8 sp[0x20];\n    s8 sp20[0x20];\n    s32 sp40;\n\n    sp40 = arg0;\n    g(&sp40, sp);\n"
        "    h(sp, sp20);\n}\n")
    assert looser.buffers("void f(void) {\n    g(sp);\n}\n", "f", ASM) == "void f(void) {\n    s8 sp[0x50];\n    g(sp);\n}\n"


def test_a_draft_without_the_stack_stays_as_it_is():
    for draft in ("void f(void) {\n    g(1);\n}\n", "extern s32 x;\n", "void f(s8 *arg0) {\n    arg0->sp = 1;\n}\n"):
        assert looser.buffers(draft, "f", ASM) == draft


def test_the_ps2s_own_wide_numbers():
    assert looser.for_ee("s64 f(u64 x);") == "long f(unsigned long x);"
    assert looser.for_ee("s128 x;") == "typedef int s128 __attribute__((mode(TI)));\ns128 x;"
    assert looser.for_ee("s32 x;") == "s32 x;"


def test_what_is_read_through_an_address_and_what_is_multiplied():
    draft = ("void f(s32 arg0, s8 *arg1) {\n    s32 temp;\n    s8 *p;\n\n    temp = (u16) *(arg0 + 2);\n"
             "    temp = arg0 * (temp + 1);\n    temp = temp * *(arg0 + 4);\n    *temp = 1;\n    *p = *(s16 *)(arg1 + 2);\n"
             "    *(arg0 + *(temp + 4))(temp);\n}\n")
    assert looser.loosen(draft, "f") == (
        "void f(s32 arg0, s8 *arg1) {\n    s32 temp;\n    s8 *p;\n\n    temp = (u16) *(s32 *)(arg0 + 2);\n"
        "    temp = arg0 * (temp + 1);\n    temp = temp * *(s32 *)(arg0 + 4);\n    *(s32 *)temp = 1;\n"
        "    *p = *(s16 *)(arg1 + 2);\n    (*(s32 (**)())(arg0 + *(s32 *)(temp + 4)))(temp);\n}\n")
