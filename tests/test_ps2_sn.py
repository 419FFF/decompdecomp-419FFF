"""What SN Systems' PS2 games need of the build: their assembler's nops, and small data only where a game uses it."""

import shutil
import struct
import subprocess

import pytest

from decompnet import toolchains
from decompnet.compiler import compile_source
from decompnet.consoles.ps2 import uses_small_data
from decompnet.project import compiler_config

TC = "ee-gcc-2.95.3"
LUI, LW_GP, NOP = 0x3C020030, 0x8F828010, 0


def _rule() -> str:
    script = toolchains.get(TC).cmd[2]
    return script[script.index("awk '") + 5:script.index("' \"$obj.s\"")]


@pytest.mark.skipif(shutil.which("awk") is None, reason="needs awk")
@pytest.mark.parametrize("first, then, nop", [
    ("mtc1\t$4,$f1", "cvt.s.w\t$f1,$f1", True),
    ("li.s\t$f0,2.50000000000000000000e0", "c.lt.s\t$f12,$f0", True),
    ("li.s\t$f0,1.5e0", "mul.s\t$f0,$f1,$f0", True),
    ("mtc1\t$0,$f2", "swc1\t$f2,0($4)", True),
    ("mtc1\t$0,$f2", "s.s\t$f2,0($4)", True),
    ("mtc1\t$0,$f2", "mul.s\t$f2,$f3,$f4", False),  # written, not read
    ("mtc1\t$0,$f2", "li.s\t$f2,1.0e0", False),
    ("mtc1\t$0,$f2", "add.s\t$f1,$f20,$f21", False),  # $f20 isn't $f2
    ("li.s\t$f0,1.5e0", "j\t$31", False),
    ("mfc1\t$2,$f0", "add.s\t$f1,$f0,$f0", False),
])
def test_a_nop_goes_before_what_reads_a_register_just_moved_to(first, then, nop):
    asm = f"\t{first}\n\t#nop\n\t.set\tnoreorder\n$L5:\n\t{then}\n"
    out = subprocess.run(["awk", _rule()], input=asm, capture_output=True, text=True, check=True).stdout
    assert out == asm.replace(f"\t{then}\n", f"\tnop\n\t{then}\n" if nop else f"\t{then}\n")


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
