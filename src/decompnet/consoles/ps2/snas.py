"""What SN Systems' assembler did for the Emotion Engine that GNU as doesn't: nops around the processor's bugs and
hazards. The GCC pack of a ProDG game comes with GNU as, so its compiler's assembly passes through here first
(toolchains.toml, ee-gcc-2.95.3): stdin to stdout. It runs by itself in the compile's sandbox: standard library only.

The rules are one game's code, all 5,562 functions of it:
- a move to a float register (mtc1, li.s), then a nop, then an instruction that reads it (2,800 places, no exception);
- a float compare, then a nop, then the branch on it (3,383, 6 exceptions in library code);
- no nop after a move from a float register (122, 1 exception), where GNU as puts one;
- a loop is at least 6 instructions long: nops before its branch make it so. GNU as makes them 7 (all 326 short loops
  of the game have 6), but only sees a loop where the branch's label is known by then: it gets another name, given last;
- a float division or square root is no nearer than the 4th instruction after a conditional branch, nor than the 3rd
  after a label;
- a 64-bit constant (dli: any double but the roundest) is put together from 16-bit pieces, each without its leading
  zeros (all 259 of the game's, none of which GNU as makes);
- an addition to a constant (addu $4,1,$4) is an addiu whichever side the constant is on.
"""

import re
import struct
import sys

BRANCH = re.compile(r"(b|beq|bne|b[gl][te]z?|beqz|bnez|b[gl][te]zal|bal|bc1[tf]|b[gl][te]u)l?$")
COMPARE = re.compile(r"c\.\w+\.s$")
DIVIDES = re.compile(r"(div|sqrt|rsqrt)\.s$")
READS_ALL = re.compile(r"(c\.\w+\.s|swc1|s\.s|mtc1|s[bhwdq]|s[wd][lr]|b.*|j.*)$")  # no operand of it is written
SHORTEST_LOOP, AFTER_BRANCH, AFTER_LABEL = 6, 3, 2
PADDED_LOOP = 7  # GNU as's own shortest
FAR = 99
ALL = (1 << 64) - 1


class Instruction:
    def __init__(self, line: int, text: str, filled: bool):
        self.line, self.filled = line, filled  # filled: the compiler fills its delay slot (.set noreorder)
        self.op, *rest = text.split(None, 1)
        self.args = [a.strip() for a in rest[0].split(",")] if rest else []
        self.before = self.after = 0  # nops
        self.to = ""  # another name for the label it branches to
        self.head: list[str] = []
        self.tail: list[str] = []

    def reads(self, register: str) -> bool:
        read = self.args if READS_ALL.match(self.op) else self.args[1:]
        return any(register in re.findall(r"\$\w+", a) for a in read)

    def branches(self) -> bool:
        return bool(BRANCH.match(self.op))

    def slot(self) -> int:
        """The delay slot of a jump the compiler left to the assembler, which puts a nop in it."""
        return int(not self.filled and (self.op[0] == "j" or self.branches()))

    def size(self) -> int:
        """How many instructions it becomes: the assembler expands some."""
        if self.op == "li.s":
            bits, = struct.unpack("<I", struct.pack("<f", float(self.args[1])))
            return 1 if not bits else 2 if not bits & 0xFFFF else 3
        if self.op == "li":
            try:
                value = int(self.args[1], 0) & 0xFFFFFFFF
            except ValueError:
                return 1
            return 1 if value < 0x10000 or value >= 0xFFFF8000 or not value & 0xFFFF else 2
        named = bool(self.args) and re.match(r"[A-Za-z_.]", self.args[-1]) and not self.branches() and self.op[0] != "j"
        return 2 if self.op == "la" or named else 1

    def alone(self) -> None:
        """GNU as adds nothing around this one, not even in its delay slot: what's needed is written out."""
        if not self.filled:
            self.head.insert(0, "\t.set\tnoreorder")
            self.tail += ["\tnop"] * self.slot() + ["\t.set\treorder"]

    def all(self) -> int:
        return self.before + self.size() + self.slot() + self.after


def pieces(value: int) -> list[tuple[str, int]] | None:
    """What a 64-bit constant is loaded with, as (instruction, number); None: the same as GNU as does it."""
    value &= ALL
    ones = 64 - (~value & ALL).bit_length()  # leading ones
    if value < 0x10000 or ones >= 32 or value < 1 << 31:
        return None
    if ones > 16:  # a negative one of up to 47 bits: its upper 32 as li loads them
        low = 33 - ones
        first, rest = value >> low & 0xFFFFFFFF, value & (1 << low) - 1
        found = [("lui", first >> 16), *([("ori", first & 0xFFFF)] if first & 0xFFFF else []), ("dsll", low)]
        return found + ([("ori", rest)] if rest else [])
    at = max(value.bit_length() - 16, 0)
    found = [("ori", value >> at)]
    rest = value & (1 << at) - 1
    while at:
        low = max(rest.bit_length() - 16, 0) if rest else 0
        found.append(("dsll", at - low))
        if rest:
            found.append(("ori", rest >> low))
        rest &= (1 << low) - 1
        at = low
    return found


def written_out(lines: list[str]) -> list[str]:
    """The instructions SN's assembler makes another way than GNU as, as it does."""
    out, filled = [], False
    for line in lines:
        text = re.sub(r"\s*#.*", "", line).strip()
        if text.startswith(".set"):
            filled = "noreorder" in text or filled and "reorder" not in text
        if not filled and (m := re.match(r"dli\s+(\$\w+)\s*,\s*(-?\w+)$", text)):
            try:
                found = pieces(int(m.group(2), 0))
            except ValueError:
                found = None
            if found:
                to, held = m.group(1), "$0"
                for op, number in found:
                    out.append(f"\tlui\t{to},{number:#x}" if op == "lui" else f"\t{op}\t{to},{held},{number:#x}")
                    held = to
                continue
        if m := re.match(r"(d?addu)\s+(\$\w+)\s*,\s*(-?\d+)\s*,\s*(\$\w+)$", text):
            line = "\t{0}\t{1},{3},{2}".format(*m.groups())
        out.append(line)
    return out


def read(lines: list[str]) -> tuple[list[Instruction], dict[str, int]]:
    """The code's instructions, and the place among them each label stands before."""
    found: list[Instruction] = []
    labels: dict[str, int] = {}
    filled, code = False, True
    for at, line in enumerate(lines):
        text = re.sub(r"\s*#.*", "", line).strip()
        if re.match(r"[\w$.]+:$", text):
            labels[text[:-1]] = len(found)
        elif text.startswith("."):
            words = text.split()
            if words[0] == ".set" and words[1:2] in (["noreorder"], ["reorder"]):
                filled = words[1] == "noreorder"
            elif words[0] in (".text", ".data", ".rdata", ".sdata", ".bss", ".sbss", ".section"):
                code = ".text" in text
        elif text and code:
            found.append(Instruction(at, text, filled))
    return found, labels


def hazards(code: list[Instruction], labels: dict[str, int]) -> None:
    targets = set(labels.values())
    for k, (this, then) in enumerate(zip(code, code[1:]), 1):
        moved_to = this.args[1] if this.op == "mtc1" else this.args[0] if this.op == "li.s" else None
        if moved_to and then.reads(moved_to):
            then.before = 1  # (after a label that stands between them)
        elif COMPARE.match(this.op) and then.op.startswith("bc1") and k in targets and not this.filled:
            this.head.append("\t.set\tnoreorder")  # the nop goes after the label, where GNU as puts it before
            then.before = 1
            if not then.filled:
                then.tail += ["\tnop", "\t.set\treorder"]
        elif COMPARE.match(this.op) and then.op.startswith("bc1") and not then.filled:
            this.after = 1  # (GNU as does this one itself where the compiler fills the branch's slot)
        elif this.op == "mfc1" and not this.filled and then.reads(this.args[0]):
            this.head.append("\t.set\tnoreorder")  # GNU as adds nothing here
            if not then.filled:
                then.tail += ["\tnop"] * then.slot() + ["\t.set\treorder"]


def distances(code: list[Instruction], labels: dict[str, int]) -> dict[str, str]:
    """The nops that keep the distances, and the other names of short loops' labels."""
    names: dict[str, str] = {}
    targets = set(labels.values())
    branch = label = FAR  # instructions since the last one
    for k, this in enumerate(code):
        if k in targets:
            label = 0
        if DIVIDES.match(this.op):
            this.before = max(this.before, AFTER_BRANCH - branch, AFTER_LABEL - label)
        start = labels.get(this.args[-1]) if this.branches() and this.args else None
        if start is not None and start <= k and (this.op != "b" or start == k):  # (a jump back, or an empty endless loop)
            loop = sum(i.all() for i in code[start:k + 1]) + this.filled
            if loop < SHORTEST_LOOP:
                this.before += SHORTEST_LOOP - loop
                if not this.tail:
                    this.alone()  # (it would move a nop into the slot, one short again)
            if loop <= PADDED_LOOP:
                this.to = names.setdefault(this.args[-1], f"$LSN{len(names)}")
        label += this.all()
        branch = this.slot() if this.branches() and this.op != "b" else branch + this.all()
    return names


def assembled_as_sn(text: str) -> str:
    lines = written_out(text.split("\n"))
    code, labels = read(lines)
    hazards(code, labels)
    names = distances(code, labels)
    for i in code:
        if i.to:
            lines[i.line] = lines[i.line].replace(i.args[-1], i.to)
        lines[i.line] = "\n".join([*i.head, *["\tnop"] * i.before, lines[i.line], *["\tnop"] * i.after, *i.tail])
    return "\n".join(lines) + "".join(f"\t.text\n{name}={label}\n" for label, name in names.items())


if __name__ == "__main__":
    sys.stdout.write(assembled_as_sn(sys.stdin.read()))
