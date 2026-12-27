"""What SN Systems' PS2 games need of the build: their assembler's nops, and small data only where a game uses it."""

import struct

import pytest

from decompnet import toolchains
from decompnet.compiler import compile_source
from decompnet.consoles.ps2 import uses_small_data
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
