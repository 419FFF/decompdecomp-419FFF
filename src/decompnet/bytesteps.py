"""m2c's pointer steps, as C counts them.

m2c writes what the assembly does to an address, in bytes: a loop over words ends in `var_2 += 4` with `s32 *var_2`,
and a table is read as `*((arg0 * 4) + &D_002DFB48)`. C counts elements, so the draft moved 16 bytes, and a function
that was right but for that scored just short of a match (26 of one PS2 game's, all untouched by any agent).
"""

from __future__ import annotations

import re

_SIZES = {"s8": 1, "u8": 1, "char": 1, "void": 1, "M2C_UNK8": 1, "s16": 2, "u16": 2, "short": 2, "M2C_UNK16": 2,
          "s32": 4, "u32": 4, "int": 4, "long": 4, "f32": 4, "float": 4, "M2C_UNK": 4, "M2C_UNK32": 4,
          "s64": 8, "u64": 8, "f64": 8, "double": 8}
_TYPE = r"(?:(?:unsigned|signed|const|volatile) )*(?:%s)" % "|".join(sorted(_SIZES, key=len, reverse=True))
_POINTER = re.compile(rf"(?<![\w*])({_TYPE}) (\*+) ?(\w+)(?=\s*[;,)=])")
_EXTERN = re.compile(rf"(?m)^\s*extern ({_TYPE}) (\*?) ?(\w+)(\[[^\]]*\])?;")
_STEP = re.compile(r"(?m)^(\s*)(\w+) ([+-])= ([^;\n]+);")
_READ = re.compile(r"(?:(?<=\breturn )|(?<![\w)\]])(?<![\w)\]] ))\*\(")  # `*(`, not a product's
_PLAIN = re.compile(rf"\s*{_TYPE} \**\w+( = [^+]*)?;")  # a declaration that adds nothing


def _size(ctype: str, stars: str) -> int:
    """The bytes of what a pointer with these stars points at (a pointer: the consoles m2c reads have 4)."""
    return 4 if len(stars) > 1 else _SIZES[ctype.split()[-1]]


def _pointers(before: str, body: str) -> dict[str, tuple[int, str]]:
    """The draft's pointers to more than a byte, `&D_...` of its externs too: name -> (bytes it points at, type)."""
    found = {name: (_size(ctype, stars), f"{ctype} {stars}") for ctype, stars, name in _POINTER.findall(body)}
    for ctype, star, name, array in _EXTERN.findall(before + body):
        if array:
            found.setdefault(name, (_size(ctype, star + "*"), f"{ctype} {star}*"))
        elif star:
            found.setdefault(name, (_size(ctype, star), f"{ctype} *"))
        found["&" + name] = (_size(ctype, star + "*"), f"{ctype} {star}*")
    return {name: held for name, held in found.items() if held[0] > 1}


def _added(text: str, at: re.Match) -> bool:
    """Whether something is added to the name there, or it to something."""
    return text[:at.start()].rstrip(" (").endswith(" +") or re.match(r"\s*[+-] ", text[at.end():]) is not None


def _closing(text: str, opening: int) -> int:
    depth = 0
    for i in range(opening, len(text)):
        depth += (text[i] == "(") - (text[i] == ")")
        if depth == 0:
            return i
    return len(text)


def in_elements(draft: str, name: str) -> str:
    """The draft of the function `name` with its pointer steps in C's units. What it can't read stays as it was."""
    start = re.search(rf"(?m)^[^\n;]*\b{re.escape(name)}\([^;{{]*\)\s*\{{", draft)
    if start is None:
        return draft
    pointers = _pointers(draft[:start.start()], draft[start.start():])
    if not pointers:
        return draft
    names = "|".join(sorted(map(re.escape, pointers), key=len, reverse=True))
    used = re.compile(rf"(?<![\w&>.)*])({names})(?![\w\[(])")

    def step(m: re.Match) -> str:
        indent, var, sign, by = m.groups()
        if var not in pointers:
            return m[0]
        size, ctype = pointers[var]
        number = int(by, 0) if re.fullmatch(r"0x[0-9A-Fa-f]+|\d+", by) else None
        if number is None or number % size:
            return f"{indent}{var} = ({ctype})((s8 *){var} {sign} ({by}));"
        count = number // size
        return f"{indent}{var} {sign}= {count if count < 10 else f'0x{count:X}'};"

    def read(line: str) -> str:
        """`*(offset + pointer)`: what's read there is still of the pointer's type."""
        out, done = [], 0
        for m in _READ.finditer(line):
            inner = line[m.end():_closing(line, m.end() - 1)]
            held = [x[1] for x in used.finditer(inner) if _added(inner, x)]
            if m.start() >= done and len(held) == 1:
                out.append(f"{line[done:m.start()]}*({pointers[held[0]][1]})(")
                done = m.end()
        return "".join(out) + line[done:]

    def line_of(line: str) -> str:
        if _PLAIN.fullmatch(line):
            return line
        line = read(line)
        return used.sub(lambda m: f"(s8 *){m[1]}" if _added(line, m) else m[1], line)

    body = _STEP.sub(step, draft[start.end():])
    return draft[:start.end()] + "\n".join(map(line_of, body.split("\n")))
