"""Find functions that look alike: same instructions in a similar order.

Copy-pasted code, shared inlined helpers and template instantiations compile to look-alikes. A matched look-alike is the best starting point there is: its C often needs only
small changes. Comparison is on mnemonic sequences (operands differ between copies), pre-filtered by length
and instruction mix so that ranking a whole game stays fast.
"""

from __future__ import annotations

import math
from collections import Counter
from difflib import SequenceMatcher

MAX_OPS = 800  # compare at most this many instructions of very large functions


def mips_mnemonics(code: bytes, big_endian: bool = True, vram: int = 0, cpu: str = "") -> list[str]:
    """A MIPS function's instructions by name (operands differ between copies of the same code). `cpu`: the
    console's processor variant (Console.cpu_variant): read as plain MIPS, a PSP's vadd, vsub and vdiv would all be
    daddi, and unlike code would look alike."""
    import rabbitizer

    from .arch import mips

    category = mips.rabbitizer_category(cpu)
    order = "big" if big_endian else "little"
    out = []
    for i in range(0, len(code) - 3, 4):
        word = int.from_bytes(code[i:i + 4], order)
        out.append(rabbitizer.Instruction(word, vram + i, category).getOpcodeName())
    return out


def mnemonics(lines: list[str]) -> list[str]:
    """Mnemonics from formatted instructions ("lwz r3, 0x10(r31)" -> "lwz")."""
    return [l.split(None, 1)[0].lower() for l in lines if l.strip()]


def score(a: list[str], b: list[str]) -> float:
    """0..1, 1 = the same instruction sequence."""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a[:MAX_OPS], b[:MAX_OPS], autojunk=False).ratio()


def rank(target: list[str], candidates: dict[str, list[str]], top: int = 5, floor: float = 0.6) -> list[tuple[str, float]]:
    """The `top` candidates most similar to `target`, best first, at least `floor` similar."""
    n_target = len(target)
    if n_target < 4:  # tiny functions all look alike
        return []
    th = Counter(target)
    na = math.sqrt(sum(v * v for v in th.values()))
    th_get = th.get
    inv_min_ratio = 1 / 0.6
    rough = []
    for name, ops in candidates.items():
        n_ops = len(ops)
        if not n_ops or not (0.6 <= n_ops / n_target <= inv_min_ratio):
            continue
        bh = Counter(ops)
        dot = 0
        nb_sq = 0
        for k, v in bh.items():
            nb_sq += v * v
            tv = th_get(k, 0)
            if tv:
                dot += v * tv
        c = dot / (na * math.sqrt(nb_sq)) if dot else 0.0
        if c >= floor:
            rough.append((c, name))
    rough.sort(reverse=True)
    exact = [(name, score(target, candidates[name])) for _, name in rough[:150]]
    exact = [(n, s) for n, s in exact if s >= floor]
    exact.sort(key=lambda x: -x[1])
    return exact[:top]
