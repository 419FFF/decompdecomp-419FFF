"""m2c's drafts made to compile where they don't: what it writes for a person to read isn't always C a compiler takes.

Autopilot tries a draft as it is first and then like this. A draft that doesn't compile gets no score, so nobody could
see how near it was: of 560 such drafts in one PS2 game 490 compiled after this, and 11 were right as they stood."""

from __future__ import annotations

import re

_PROTO = re.compile(r"^(\s*(?:extern\s+)?)(\w[\w ]*?[ *]+)(\w+)\(([^()]*)\);(\s*(?:/\*.*\*/)?\s*)$", re.M)
_CAST = re.compile(r"\s*(?:const\s+|volatile\s+)*(?:unsigned\s+|signed\s+)?\w+\s*\*+\s*\)")
# what comes before a `*` that reads through an address, not one that multiplies: an operator, or a cast
_BEFORE = r"((?:^|[=(,;{!&|<>+\-~?:]|[*/%] |return|\((?:unsigned )?(?:[suf]\d+|long|M2C_UNK\d*)\))\s*)"
_DEREF = re.compile(_BEFORE + r"\*\((?!\*)", re.M)
_NUMBER = re.compile(r"^\s*(?:[su](?:8|16|32)|M2C_UNK) (\w+);", re.M)
_PARAMETER = re.compile(r"\b[su](?:8|16|32) (\w+)")
_STACK = re.compile(r"\b(sp[0-9A-F]+|unksp[0-9A-F]+|saved_reg_\w+)\b")
_KEYWORDS = {"return", "typedef", "else", "goto"}
_STATEMENT = ("", ";", "{", "}", ")", "/", ":")  # what comes before a call whose result nobody uses


def _arguments(code: str, start: int) -> int:
    """How many arguments a call has, from just after its opening bracket."""
    depth, commas, i = 1, 0, start
    while depth and i < len(code):
        depth += (code[i] in "([{") - (code[i] in ")]}")
        commas += code[i] == "," and depth == 1
        i += 1
    return commas + 1 if code[start:i - 1].strip() else 0


def _through_addresses(body: str, numbers: set[str]) -> str:
    """Each address the code reads through without saying of what: of a number, or of a function where it's called."""
    done, at = "", 0
    while m := _DEREF.search(body, at):
        start = m.end()
        done += body[at:m.start()] + m.group(1)
        at = m.start() + len(m.group(1))
        if _CAST.match(body, start):
            done, at = done + body[at:start], start
            continue
        depth, end = 1, start
        while depth and end < len(body):
            depth += (body[end] == "(") - (body[end] == ")")
            end += 1
        if body[end:end + 1] == "(":
            done += f"(*(s32 (**)())({_through_addresses(body[start:end - 1], numbers)}))"
            at = end
        else:
            done, at = done + "*(s32 *)(", start
    body = done + body[at:]
    if numbers:
        body = re.sub(_BEFORE + rf"\*({'|'.join(map(re.escape, sorted(numbers)))})\b(?!\()", r"\1*(s32 *)\2", body, flags=re.M)
    return body


def loosen(draft: str, name: str) -> str:
    """A function it calls with another number of arguments than it declares takes any, one whose result it uses returns
    something, a number it reads through is an address, the stack it names is declared, and `void *` counts in bytes."""
    head = re.compile(rf"\b{re.escape(name)}\s*\([^;{{]*\)\s*\{{")
    if not head.search(draft):
        return draft
    out = draft
    for m in _PROTO.finditer(draft):
        pre, kind, called, args, tail = m.groups()
        if called == name or kind.split()[0] in _KEYWORDS:
            continue
        rest = draft[:m.start()] + " " * (m.end() - m.start()) + draft[m.end():]
        calls = list(re.finditer(rf"(\S?)\s*\b{called}\s*\(", rest))
        declared = 0 if args.strip() in ("", "void") else args.count(",") + 1
        if any(_arguments(rest, c.end()) != declared for c in calls):
            args = ""
        if kind.strip() == "void" and any(c.group(1) not in _STATEMENT for c in calls):
            kind = "s32 "
        out = out.replace(m.group(0), f"{pre}{kind}{called}({args});{tail}")
    at = head.search(out).end()
    body = out[at:].replace("*(void *)", "*(s32 *)")
    body = _through_addresses(body, set(_NUMBER.findall(body)) | set(_PARAMETER.findall(head.search(out).group(0))))
    unknown = [v for v in dict.fromkeys(_STACK.findall(body))
               if not re.search(rf"^\s*[\w ]+[ *]+{v}\s*(?:\[[^\]]*\])?;", out, re.M)]
    if unknown:
        body = "\n" + "".join(f"    s32 {v};\n" for v in unknown) + body.lstrip("\n")
    return re.sub(r"\bvoid \*(?=\s*\w+\s*[;,)=(])", "s8 *", out[:at] + body)


_SAVED = re.compile(r"\bs[dqw]c?1?\s+\$(?:3[01]|1[6-9]|2[0-3]|f2\d),\s*(0x[0-9A-Fa-f]+|\d+)\(\$(?:29|sp)\)")
_PLACE = re.compile(r"^( *)([\w ]+?)( \**)(sp([0-9A-F]*))(\[\w+\])?;\n", re.M)
_PLAIN = ("s8", "s32", "M2C_UNK")


def buffers(draft: str, name: str, asm: str) -> str:
    """The stack's places a MIPS draft only passes on by address are buffers: each as long as up to the next one, the
    last up to the registers the function saves. m2c names the first `sp` without declaring it."""
    head = re.search(rf"\b{re.escape(name)}\s*\([^;{{]*\)\s*\{{\n?", draft)
    if not head:
        return draft
    top, body = draft[:head.end()], draft[head.end():]
    if re.search(r"(?<![\w>.])sp\b(?!\s*\()", body) and not re.search(r"^\s*[\w ]+[ *]+sp\s*[\[;]", body, re.M):
        body = f"    s8 sp;\n{body}"
    places = {int(m.group(5) or "0", 16): m for m in _PLACE.finditer(body)}
    if not places:
        return draft
    saved = [int(v, 0) for v in _SAVED.findall(asm)]
    ends = [*sorted(places), min((v for v in saved if v > max(places)), default=max(places) + 0x10)]
    for start, end in reversed(list(zip(ends, ends[1:], strict=False))):
        place = places[start]
        indent, kind, stars, var = place.group(1, 2, 3, 4)
        others = re.sub(rf"^ *[\w ]+? \**{var}(\[\w+\])?;\n", "", body, flags=re.M)
        if stars.strip() or kind.strip() not in _PLAIN or (var != "sp" and re.search(rf"(?<![&\w]){var}\b", others)):
            continue  # read or written by its own name: a variable
        body = body.replace(place.group(0), f"{indent}s8 {var}[{hex(end - start)}];\n")
        body = re.sub(rf"&{var}\b", var, body)
    return top + body


def for_ee(draft: str) -> str:
    """The PS2's GCC has its 64-bit numbers in `long` (`long long` it can't compute with), and 128-bit ones by mode."""
    draft = re.sub(r"\bu64\b", "unsigned long", re.sub(r"\bs64\b", "long", draft))
    if re.search(r"\bs128\b", draft):
        draft = f"typedef int s128 __attribute__((mode(TI)));\n{draft}"
    return draft
