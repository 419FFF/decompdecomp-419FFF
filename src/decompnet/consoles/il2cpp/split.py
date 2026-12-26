"""The game's own methods out of GameAssembly.dll into COFF objects objdiff can score against.

Names and the list of methods come from Il2CppDumper's dump.cs; bounds from the program's .pdata. Each call, jump and
data access that leaves a function becomes a relocation against a named symbol, as the compiler's own objects have, so
C++ that compiles to the same instructions and names the same things scores 100%.
"""

from __future__ import annotations

import bisect
import re
import struct
from pathlib import Path

import capstone
from capstone import x86_const

from ..pc import scratch

SET_ASIDE = ("BehaviorDesigner", "Sirenix", "FMOD", "FMODUnity", "Cinemachine", "DG.", "TMPro", "Spine", "PixelCrushers",
             "Language.Lua")  # (Language.Lua: the Lua engine Pixel Crushers' Dialogue System brings)
PER_UNIT = 40  # functions


class Program:
    def __init__(self, path: Path):
        self.d = d = Path(path).read_bytes()
        pe, = struct.unpack_from("<I", d, 0x3C)
        n, opt = struct.unpack_from("<H", d, pe + 6)[0], struct.unpack_from("<H", d, pe + 20)[0]
        self.sections = []
        for i in range(n):
            a = pe + 24 + opt + 40 * i
            size, rva, raw_size, raw = struct.unpack_from("<IIII", d, a + 8)
            self.sections.append((d[a:a + 8].rstrip(b"\0").decode(), rva, size, raw, raw_size))
        # .pdata records a function in parts (chained unwind information): one entry alone can be its first few bytes
        image = scratch.read_pe(d)
        self.ends = {start - image.image_base: end - image.image_base for start, end in scratch.pdata_extents(image)}

    def section(self, rva: int):
        return next((s for s in self.sections if s[1] <= rva < s[1] + max(s[2], s[4])), None)

    def bytes(self, rva: int, n: int) -> bytes:
        s = self.section(rva)
        return self.d[s[3] + rva - s[1]:s[3] + rva - s[1] + n] if s else b""


def clean(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text.replace(".ctor", "ctor").replace(".cctor", "cctor")).strip("_")


def read_dump(path: Path):
    """(all method names by rva, the game's methods by rva -> (class, name), class -> fields lines)."""
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    images = [(m[1], int(m[2])) for line in lines[:400] if (m := re.match(r"// Image \d+: (\S+) - (\d+)", line))]
    k = next(i for i, (name, _) in enumerate(images) if name == "Assembly-CSharp.dll")
    first, last = images[k][1], images[k + 1][1] if k + 1 < len(images) else 10 ** 9
    every, game, fields = {}, {}, {}
    cls, namespace, mine, rva = "", "", False, None
    for line in lines:
        if line.startswith("// Namespace:"):
            namespace = line[13:].strip()
        elif m := re.match(r"^[^\t/\[].*?\b(?:class|struct|interface|enum) (\S.*?) // TypeDefIndex: (\d+)", line):
            cls = m[1].split(" :")[0]
            full = f"{namespace}.{cls}" if namespace else cls
            mine = first <= int(m[2]) < last and not full.startswith(SET_ASIDE)
        elif m := re.match(r"^\t// RVA: 0x([0-9A-F]+) ", line):
            rva = int(m[1], 16)
        elif rva is not None and (m := re.match(r"^\t(?!\[|//)[^(]*?([.\w]+)(?:<[^()]*>)?\(", line)):
            name = f"{clean(cls)[:60]}__{clean(m[1])[:60]}_{rva:X}"
            every.setdefault(rva, name)
            if mine:
                game.setdefault(rva, (f"{namespace}.{cls}" if namespace else cls, name, line.strip()))
            rva = None
        elif mine and line.startswith("\t") and re.search(r"; // 0x[0-9A-F]+$", line):
            fields.setdefault(f"{namespace}.{cls}" if namespace else cls, []).append(line.strip())
    return every, game, fields


class Splitter:
    def __init__(self, program: Program, every: dict, game: dict):
        self.p, self.every, self.game = program, every, game
        self.starts = sorted(set(every) | set(program.ends))
        self.md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
        self.md.detail = True

    def size(self, rva: int) -> int:
        if rva in self.p.ends:
            return self.p.ends[rva] - rva
        i = bisect.bisect_right(self.starts, rva)  # a leaf function has no .pdata entry
        limit = min(self.starts[i] - rva if i < len(self.starts) else 4096, 4096)
        code = self.p.bytes(rva, limit)
        end = code.find(b"\xcc\xcc")
        code = code[:end] if end >= 0 else code
        return len(code.rstrip(b"\xcc"))

    def symbol(self, target: int, ins) -> str:
        section = self.p.section(target)
        if section and section[0] == ".rdata":  # the constants the compiler names by their value
            width = {"ss": 4, "sd": 8}.get(ins.mnemonic[-2:])
            if ins.mnemonic.startswith(("mov", "add", "sub", "mul", "div", "com", "ucom", "min", "max")) and width:
                return "__real@" + self.p.bytes(target, width)[::-1].hex()
            if ins.mnemonic in ("movaps", "movups", "movdqa", "movdqu", "xorps", "andps"):
                return "__xmm@" + self.p.bytes(target, 16)[::-1].hex()
        return f"d_{target:X}"

    def function(self, rva: int):
        """(code with relocated fields zeroed, [(offset, symbol, COFF type)])."""
        code = bytearray(self.p.bytes(rva, self.size(rva)))
        relocations = []
        for ins in self.md.disasm(bytes(code), rva):
            at = ins.address - rva
            if ins.group(x86_const.X86_GRP_CALL) or ins.group(x86_const.X86_GRP_JUMP):
                op = ins.operands[0]
                if op.type == x86_const.X86_OP_IMM and ins.size >= 5 and not rva <= op.imm < rva + len(code):
                    where = at + ins.size - 4
                    relocations.append((where, self.every.get(op.imm, f"f_{op.imm:X}"), 4))
                    code[where:where + 4] = bytes(4)
                    continue
            for op in ins.operands:
                if op.type == x86_const.X86_OP_MEM and op.mem.base == x86_const.X86_REG_RIP:
                    where = at + ins.disp_offset
                    after = ins.size - ins.disp_offset - 4  # bytes of the instruction after the address
                    relocations.append((where, self.symbol(ins.address + ins.size + op.mem.disp, ins), 4 + after))
                    code[where:where + 4] = bytes(4)
        return bytes(code), relocations


def coff(functions: list) -> bytes:
    """An x64 object with one code section per function: [(name, code, relocations)]."""
    strings, names, symbols = bytearray(), {}, []

    def symbol(name: str, section: int = 0, kind: int = 0) -> int:
        if name in names:
            if section:
                symbols[names[name]] = (name, section, kind)
        else:
            names[name] = len(symbols)
            symbols.append((name, section, kind))
        return names[name]

    bodies = []
    for number, (name, code, relocations) in enumerate(functions, 1):
        symbol(name, number, 0x20)
        bodies.append((code, [(where, symbol(target), kind) for where, target, kind in relocations]))
    at = 20 + 40 * len(bodies)
    headers, data = bytearray(), bytearray()
    for code, relocations in bodies:
        raw, table = at + len(data), at + len(data) + len(code)
        headers += struct.pack("<8sIIIIIIHHI", b".text$mn", 0, 0, len(code), raw, table if relocations else 0, 0,
                               len(relocations), 0, 0x60500020)
        data += code + b"".join(struct.pack("<IIH", *r) for r in relocations)
    table = bytearray()
    for name, section, kind in symbols:
        encoded = name.encode()
        if len(encoded) <= 8:
            field = encoded.ljust(8, b"\0")
        else:
            field = struct.pack("<II", 0, 4 + len(strings))
            strings += encoded + b"\0"
        table += field + struct.pack("<IhHBB", 0, section, kind, 2, 0)
    head = struct.pack("<HHIIIHH", 0x8664, len(bodies), 0, at + len(data), len(symbols), 0, 0)
    return head + headers + data + table + struct.pack("<I", 4 + len(strings)) + strings


def split(dll: Path, dump: Path, root: Path) -> int:
    """Write build/obj/<unit>.obj and a commented src/<unit>.cpp per class; returns how many functions."""
    every, game, fields = read_dump(dump)
    splitter = Splitter(Program(dll), every, game)
    classes: dict[str, list] = {}
    for rva in sorted(game):
        if splitter.size(rva) > 0:
            classes.setdefault(game[rva][0], []).append(rva)
    (root / "build" / "obj").mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir(parents=True, exist_ok=True)
    units, used, total = [], set(), 0
    for cls, rvas in classes.items():
        for part in range(0, len(rvas), PER_UNIT):
            unit = base = clean(cls)[:80] or "unit"
            number = 1
            while unit.lower() in used:
                number += 1
                unit = f"{base}_{number}"
            used.add(unit.lower())
            chunk = rvas[part:part + PER_UNIT]
            (root / "build" / "obj" / f"{unit}.obj").write_bytes(
                coff([(game[r][1], *splitter.function(r)) for r in chunk]))
            source = root / "src" / f"{unit}.cpp"
            if not source.exists():
                notes = [f"// Class {cls}", "// Fields:", *[f"//   {f}" for f in fields.get(cls, [])[:80]], "// Methods:",
                         *[f"//   {game[r][1]}: {game[r][2]}" for r in chunk]]
                source.write_text("\n".join(notes) + '\n#include "common.h"\n', encoding="utf-8", newline="\n")
            units.append(unit)
            total += len(chunk)
    (root / "units.txt").write_text("\n".join(units) + "\n", encoding="utf-8", newline="\n")
    return total
