"""Cut .text into small units: rewrite splits.txt with one entry per run of neighbouring functions, named after the
class most of them belong to (from the program's vtables).
usage: make_units.py DEFAULT_EXE SYMBOLS_TXT SPLITS_TXT"""
import collections
import re
import struct
import sys

SOFT, HARD = 8 * 1024, 24 * 1024  # end a unit at a change of class past SOFT bytes, always past HARD

exe = open(sys.argv[1], "rb").read()
lfanew, = struct.unpack_from("<I", exe, 0x3C)
nsec, optsize = struct.unpack_from("<H", exe, lfanew + 6)[0], struct.unpack_from("<H", exe, lfanew + 20)[0]
base, = struct.unpack_from("<I", exe, lfanew + 24 + 28)
sections = {}
for i in range(nsec):
    at = lfanew + 24 + optsize + 40 * i
    name = exe[at:at + 8].rstrip(b"\0").decode()
    vsize, rva, raw_size, raw = struct.unpack_from("<IIII", exe, at + 8)
    sections[name] = (base + rva, vsize, raw)

symbols = [(m[1], m[2], int(m[3], 16), m[4]) for m in re.finditer(
    r"^(\S+) = (\.\w+):0x([0-9A-F]+); // (.*)$", open(sys.argv[2]).read(), re.M)]
text = sorted((a, int(re.search(r"size:0x([0-9A-F]+)", attr)[1], 16) if "size:" in attr else 0, name, "type:function" in attr)
              for name, section, a, attr in symbols if section == ".text")
functions = [(a, size, name) for a, size, name, is_function in text if is_function]
starts = {a for a, _, _ in functions}

# which class each function belongs to: the first vtable that lists it
rdata, rsize, rraw = sections[".rdata"]
owner = {}
for name, section, address, _ in sorted(symbols, key=lambda s: s[2]):
    m = re.match(r"\?\?_7(.+?)@@6B", name)
    if section != ".rdata" or not m:
        continue
    cls = "_".join(reversed(m[1].split("@")))
    cls = re.sub(r"[^A-Za-z0-9_]+", "_", cls).strip("_")[:60] or "anon"
    at = address
    while at + 4 <= rdata + rsize:
        target, = struct.unpack_from(">I", exe, rraw + at - rdata)
        if target not in starts:
            break
        owner.setdefault(target, cls)
        at += 4

# data that sits in .text right before its function (exception handler records) must stay with it
glued = {a + size for a, size, name, is_function in text if not is_function and name.startswith("except_data_")}

units, current, last = [], [], None
for i, (address, size, name) in enumerate(functions):
    cls = owner.get(address)
    begin = address - 8 if address in glued else address
    if current:
        length = begin - current[0][0]
        if length >= HARD or (length >= SOFT and cls and last and cls != last):
            units.append(current)
            current = []
    current.append((begin, address + size, cls))
    last = cls or last
units.append(current)

lines = open(sys.argv[3]).read().split("\n\n")[0].rstrip() + "\n"  # keep the Sections: block
out = [lines]
text_start, text_size, _ = sections[".text"]
named = 0
for n, unit in enumerate(units):
    start = unit[0][0]
    end = units[n + 1][0][0] if n + 1 < len(units) else max(e for _, e, _ in unit)
    counted = collections.Counter(c for _, _, c in unit if c)
    label = counted.most_common(1)[0][0] if counted else "code"
    named += bool(counted)
    out.append(f"auto/{label}_{start:08X}.cpp:\n\t.text       start:0x{start:08X} end:0x{end:08X}\n")
open(sys.argv[3], "w", newline="\n").write("\n".join(out))
sizes = sorted(units[n + 1][0][0] - units[n][0][0] for n in range(len(units) - 1))
print(f"{len(functions)} functions, {len(owner)} with a class, {len(units)} units ({named} named after a class); "
      f"unit size median {sizes[len(sizes) // 2]}, largest {sizes[-1]} bytes")
