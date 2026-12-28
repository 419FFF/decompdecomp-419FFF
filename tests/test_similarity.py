"""Tests for mnemonic similarity ranking."""

import math
from collections import Counter

from decompnet import similarity


def _reference_rank(target: list[str], candidates: dict[str, list[str]], top: int = 5, floor: float = 0.6):
    if len(target) < 4:
        return []
    th = Counter(target)
    na = math.sqrt(sum(v * v for v in th.values()))
    rough = []
    for name, ops in candidates.items():
        if not ops or not (0.6 <= len(ops) / len(target) <= 1 / 0.6):
            continue
        bh = Counter(ops)
        dot = sum(v * bh.get(k, 0) for k, v in th.items())
        nb = math.sqrt(sum(v * v for v in bh.values()))
        c = dot / (na * nb) if na and nb else 0.0
        if c >= floor:
            rough.append((c, name))
    rough.sort(reverse=True)
    exact = [(name, similarity.score(target, candidates[name])) for _, name in rough[:150]]
    exact = [(n, s) for n, s in exact if s >= floor]
    exact.sort(key=lambda x: -x[1])
    return exact[:top]


def test_rank_matches_exact_cosine_reference_across_cases():
    target = ["addiu", "sw", "lw", "addu", "slt", "bnez", "nop", "jr", "addiu", "lw"]
    candidates = {
        "identical": list(target),
        "one_diff": target[:4] + ["sltu"] + target[5:],
        "two_diff": ["subu"] + target[1:6] + ["beq"] + target[7:],
        "reordered": list(reversed(target)),
        "disjoint": ["lui", "ori", "jal", "mtc1", "add.s", "mul.s", "mfc1", "sll", "srl", "xor"],
        "too_short": target[:5],          # 5/10 = 0.5 < 0.6
        "boundary_low": target[:6],       # 6/10 = 0.6
        "boundary_high": target + target[:6],  # 16/10 = 1.6 <= 1/0.6
        "too_long": target * 2,           # 20/10 = 2.0 > 1/0.6
        "empty": [],
    }
    for floor in (0.0, 0.4, 0.6, 0.85, 1.0):
        for top in (1, 3, 10):
            got = similarity.rank(target, candidates, top=top, floor=floor)
            want = _reference_rank(target, candidates, top=top, floor=floor)
            assert got == want, (floor, top, got, want)


def test_rank_returns_empty_for_tiny_target():
    assert similarity.rank(["lw", "jr", "nop"], {"a": ["lw", "jr", "nop"]}) == []
