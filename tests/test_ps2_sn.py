"""What SN Systems' PS2 games need of the build: their assembler's nops, and small data only where a game uses it."""

import struct

import pytest

from decompnet import toolchains
from decompnet.compiler import compile_source
from decompnet.consoles.ps2 import snas, uses_small_data
from decompnet.consoles.ps2.snas import assembled_as_sn
from decompnet.project import compiler_config

TC = "ee-gcc-2.95.3"
LUI, LW_GP, NOP = 0x3C020030, 0x8F828010, 0


ALIAS = ";.text;$LSN0=$L2"


@pytest.mark.parametrize("code, wanted", [
    # a register just moved to is read
    ("mtc1 $4,$f1;cvt.s.w $f1,$f1", "mtc1 $4,$f1;nop;cvt.s.w $f1,$f1"),
    ("li.s $f0,2.5e0;c.lt.s $f12,$f0", "li.s $f0,2.5e0;nop;c.lt.s $f12,$f0"),
    ("mtc1 $0,$f2;swc1 $f2,0($4)", "mtc1 $0,$f2;nop;swc1 $f2,0($4)"),
    ("mtc1 $0,$f2;$L4:;add.s $f1,$f2,$f1", "mtc1 $0,$f2;$L4:;nop;add.s $f1,$f2,$f1"),
    ("mtc1 $0,$f2;div.s $f1,$f3,$f2", "mtc1 $0,$f2;nop;div.s $f1,$f3,$f2"),
    ("mtc1 $0,$f2;$L4:;div.s $f1,$f3,$f2", "mtc1 $0,$f2;$L4:;nop;nop;div.s $f1,$f3,$f2"),
    ("mtc1 $0,$f2;mul.s $f2,$f3,$f4", None),  # written, not read
    ("mtc1 $0,$f2;li.s $f2,1.0e0", None),
    ("mtc1 $0,$f2;add.s $f1,$f20,$f21", None),  # $f20 isn't $f2
    ("li.s $f0,1.5e0;j $31", None),
    # a compare, then the branch on it: GNU as does it itself where the compiler fills the slot
    ("c.lt.s $f1,$f2;bc1f $L9", "c.lt.s $f1,$f2;nop;bc1f $L9"),
    ("c.lt.s $f1,$f2;.set noreorder;bc1fl $L9;li $2,1;.set reorder", None),
    # no nop after a move from a float register
    ("mfc1 $5,$f1;addu $4,$5,$6", ".set noreorder;mfc1 $5,$f1;addu $4,$5,$6;.set reorder"),
    ("mfc1 $5,$f1;beq $5,$0,$L9", ".set noreorder;mfc1 $5,$f1;beq $5,$0,$L9;nop;.set reorder"),
    ("mfc1 $5,$f1;addu $4,$7,$6", None),
    # a loop of under 6 instructions
    ("$L2:;lw $4,0($4);bne $4,$0,$L2",
     "$L2:;lw $4,0($4);.set noreorder;nop;nop;nop;bne $4,$0,$LSN0;nop;.set reorder" + ALIAS),
    ("$L2:;lw $4,0($4);.set noreorder;bnel $4,$0,$L2;lw $5,0($4);.set reorder",
     "$L2:;lw $4,0($4);.set noreorder;nop;nop;nop;bnel $4,$0,$LSN0;lw $5,0($4);.set reorder" + ALIAS),
    ("$L2:;beq $4,$0,$L9;lhu $2,6($4);andi $2,$2,8;bne $2,$0,$L2",  # each empty slot counts: 6
     "$L2:;beq $4,$0,$L9;lhu $2,6($4);andi $2,$2,8;bne $2,$0,$LSN0" + ALIAS),
    ("$L2:;li $4,0x12345678;lw $5,table;bne $5,$4,$L2",  # li and lw are two instructions each
     "$L2:;li $4,0x12345678;lw $5,table;bne $5,$4,$LSN0" + ALIAS),
    ("$L2:;li $4,0x12345678;lw $5,table;lw $6,table;bne $5,$4,$L2", None),  # 8: GNU as leaves it alone
    ("c.eq.s $f0,$f1;$L4:;.set noreorder;bc1tl $L9;li $2,1;.set reorder",
     ".set noreorder;c.eq.s $f0,$f1;$L4:;.set noreorder;nop;bc1tl $L9;li $2,1;.set reorder"),
    ("bne $4,$0,$L2;$L2:;lw $4,0($4)", None),  # forward
    # a division too soon after a branch or a label
    ("bne $4,$0,$L9;div.s $f1,$f2,$f3", "bne $4,$0,$L9;nop;nop;div.s $f1,$f2,$f3"),
    (".set noreorder;bne $4,$0,$L9;li $2,1;.set reorder;addu $2,$2,$3;sqrt.s $f1,$f2",
     ".set noreorder;bne $4,$0,$L9;li $2,1;.set reorder;addu $2,$2,$3;nop;sqrt.s $f1,$f2"),
    ("$L3:;div.s $f1,$f2,$f3", "$L3:;nop;nop;div.s $f1,$f2,$f3"),
    ("$L3:;lw $2,0($3);addu $2,$2,$3;div.s $f1,$f2,$f3", None),
])
def test_what_sns_assembler_added(code, wanted):
    def asm(text):
        return "".join(line + "\n" if line.endswith(":") or "=" in line else "\t" + line.replace(" ", "\t", 1) + "\n"
                       for line in text.split(";"))
    assert assembled_as_sn(asm(code)) == asm(wanted or code)


def test_comments_and_data_are_left_alone():
    asm = '\t.rdata\n$LC0:\n\t.ascii\t"mtc1 # $f1\\000"\n\t.text\nf:\n\tmtc1\t$0,$f1\t\t# zero\n\t#nop\n\tneg.s\t$f0,$f1\n'
    assert assembled_as_sn(asm) == asm.replace("\tneg.s", "\tnop\n\tneg.s")


@pytest.mark.skipif(any(toolchains.installed(t) is None for t in (TC, "wibo")), reason=f"needs {TC} and wibo")
@pytest.mark.parametrize("body", ["p = p->next;", "p = p->next; n += p->a;"])
def test_a_short_loop_is_six_instructions(tmp_path, body):
    cfg = compiler_config(tmp_path, {"compiler": {"toolchain": TC, "flags": ["-O2", "-G0"], "timeout": 30}})
    done = compile_source(cfg, "", "struct N { struct N *next; int a; };\nint f(struct N *p) { int n = 0; do { "
                          + body + " } while (p); return n; }")
    assert done.ok, done.log
    words = struct.unpack(f"<{len(done.obj) // 4}I", done.obj[:len(done.obj) // 4 * 4])
    back = [0x10000 - (w & 0xFFFF) for w in words if w >> 26 in (5, 0x15) and w & 0xFFFF > 0xFFF0]
    assert back and back[0] == 5, back  # from the delay slot, its sixth, back to its first


def test_a_game_that_only_sets_gp_keeps_no_small_data():
    words = [LUI, NOP] * 1000
    assert not uses_small_data(struct.pack("<2001I", *words, LW_GP))  # one word of data that reads as a load
    assert uses_small_data(struct.pack("<2100I", *words, *[LW_GP] * 100))


@pytest.mark.skipif(any(toolchains.installed(t) is None for t in (TC, "wibo")), reason=f"needs {TC} and wibo")
def test_the_compiler_gives_the_nops_c_and_cpp(tmp_path):
    cfg = compiler_config(tmp_path, {"compiler": {"toolchain": TC, "flags": ["-O2", "-G0"], "timeout": 30}})
    mtc1_nop_cvt = struct.pack("<3I", 0x44840800, NOP, 0x46800860)  # mtc1 $4,$f1; nop; cvt.s.w $f1,$f1
    done = compile_source(cfg, "", "float g(int a) { return (float)a * 1.5f; }")
    assert done.ok and mtc1_nop_cvt in done.obj, done.log
    done = compile_source(cfg, "", "class C { public: float g(int a); };\nfloat C::g(int a) { return (float)a * 1.5f; }")
    assert done.ok and done.language == "c++", done.log
    bad = compile_source(cfg, "", "int f(void) { return x; }")
    assert not bad.ok and "x" in bad.log and "func.c" in bad.log


@pytest.mark.parametrize("value, made", [  # (each as the game has it)
    (0x3EE4F8B588E368F1, "ori fb93 dsll 16 ori e2d6 dsll 18 ori 8e36 dsll 12 ori 8f1"),  # the double 1e-5
    (0x0000370019000000, "ori dc00 dsll 17 ori c800 dsll 13"),
    (0x8080808080808080, "ori 8080 dsll 16 ori 8080 dsll 16 ori 8080 dsll 16 ori 8080"),
    (0x0101010101010101, "ori 8080 dsll 16 ori 8080 dsll 16 ori 8080 dsll 9 ori 101"),
    (0x0000000200000002, "ori 8000 dsll 18 ori 2"),
    (0x1000000000008001, "ori 8000 dsll 45 ori 8001"),
    (0xFFF8001FFFFFFFFF, "ori fff8 dsll 27 ori ffff dsll 16 ori ffff dsll 5 ori 1f"),
    (0xFFFFFFFBFFFFFFFF, "lui bfff ori ffff dsll 4 ori f"),
    (0x4049000000000000, "ori 8092 dsll 47"),  # 50.0
])
def test_a_64_bit_constant_is_put_together_from_pieces_without_leading_zeros(value, made):
    shown = " ".join(f"{op} {n if op == 'dsll' else format(n, 'x')}" for op, n in snas.pieces(value))
    assert shown == made


@pytest.mark.parametrize("value", [0, 1, 0x7FFFFFFF, 0xFFFF, -1, -0x80000000, 0xFFFFFFFF00000000])
def test_a_constant_gnu_as_makes_the_same_way_is_left_to_it(value):
    assert snas.pieces(value) is None


def test_the_pieces_give_the_constant():
    for value in (0x3FE199999999999A, 0xBFF8000000000001, 0x7FFFFFFFFFFFFFFF, 0x123456789, 0xFFFFFFF000000001):
        held = 0
        for op, number in snas.pieces(value):
            held = {"lui": (number << 16) - ((number & 0x8000) << 17), "ori": held | number, "dsll": held << number}[op] & snas.ALL
        assert held == value


def test_the_instructions_are_written_in_place_of_the_constant():
    assert snas.assembled_as_sn("\tdli\t$4,0x200000002\t\t# 1.0e-300\n\tjal\tf\n").split("\n")[:4] == [
        "\tori\t$4,$0,0x8000", "\tdsll\t$4,$4,0x12", "\tori\t$4,$4,0x2", "\tjal\tf"]


def test_an_addition_to_a_constant_has_it_last():
    assert "\taddu\t$4,$4,1" in snas.assembled_as_sn("\taddu\t$4,1,$4\n").split("\n")
    assert "\taddu\t$4,$5,$4" in snas.assembled_as_sn("\taddu\t$4,$5,$4\n").split("\n")
