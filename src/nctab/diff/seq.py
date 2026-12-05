"""Line-sequence diff that stays fast on huge, repetitive NC programs.

``difflib.SequenceMatcher`` is excellent on small inputs and quadratic on big ones
whose lines repeat — exactly what CAM output looks like (the same contour at fifty
depths). This module keeps difflib's answers where they are cheap and divides the
problem where they are not:

1. Inputs small enough (``len(a) * len(b) <= SMALL``) go straight to difflib, so
   ordinary diffs are exactly what they always were.
2. Otherwise lines are interned to integers, the common prefix and suffix are
   matched directly, and the middle is split at *anchors*: lines that occur in both
   sides at most ``MAX_COUNT`` times, paired in order and reduced to their longest
   increasing chain (patience / histogram diff). Each gap between anchors is solved
   the same way, so the work is roughly linear in the input.
3. A region with nothing usable in common is reported as one replacement.

The result is always a valid diff (applying the opcodes to ``a`` gives ``b``),
though on a large input it may differ from difflib's in which equal lines it
pairs up.
"""

from __future__ import annotations

import difflib
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterator, Sequence
from typing import Literal

Tag = Literal["equal", "replace", "delete", "insert"]
Opcode = tuple[Tag, int, int, int, int]

SMALL = 1_000_000
"""Largest ``len(a) * len(b)`` handed to difflib as a whole."""
MAX_COUNT = 64
"""Lines more frequent than this (in either side of a region) never anchor it."""


def opcodes(a: Sequence[str], b: Sequence[str], *, autojunk: bool = False) -> list[Opcode]:
    """Edit script turning ``a`` into ``b``, in ``SequenceMatcher.get_opcodes`` form."""
    if len(a) * len(b) <= SMALL:
        return difflib.SequenceMatcher(None, a, b, autojunk=autojunk).get_opcodes()  # type: ignore[return-value]
    ids: dict[str, int] = {}
    intern = ids.setdefault
    ia = [intern(s, len(ids)) for s in a]
    ib = [intern(s, len(ids)) for s in b]
    return _opcodes_from_blocks(_matching_blocks(ia, ib, autojunk))


def grouped(codes: list[Opcode], n: int = 3) -> Iterator[list[Opcode]]:
    """Hunks with ``n`` lines of context, as ``SequenceMatcher.get_grouped_opcodes``."""
    if not codes:
        codes = [("equal", 0, 1, 0, 1)]
    codes = list(codes)
    if codes[0][0] == "equal":
        tag, i1, i2, j1, j2 = codes[0]
        codes[0] = tag, max(i1, i2 - n), i2, max(j1, j2 - n), j2
    if codes[-1][0] == "equal":
        tag, i1, i2, j1, j2 = codes[-1]
        codes[-1] = tag, i1, min(i2, i1 + n), j1, min(j2, j1 + n)
    nn = n + n
    group: list[Opcode] = []
    for tag, i1, i2, j1, j2 in codes:
        start_a, start_b = i1, j1
        if tag == "equal" and i2 - i1 > nn:
            group.append((tag, i1, min(i2, i1 + n), j1, min(j2, j1 + n)))
            yield group
            group = []
            start_a, start_b = max(i1, i2 - n), max(j1, j2 - n)
        group.append((tag, start_a, i2, start_b, j2))
    if group and not (len(group) == 1 and group[0][0] == "equal"):
        yield group


def unified_diff(
    a: Sequence[str],
    b: Sequence[str],
    fromfile: str = "",
    tofile: str = "",
    n: int = 3,
    *,
    autojunk: bool = True,
) -> Iterator[str]:
    """``difflib.unified_diff`` (lines keep their terminators), on ``opcodes``."""
    started = False
    for group in grouped(opcodes(a, b, autojunk=autojunk), n):
        if not started:
            started = True
            yield f"--- {fromfile}\n"
            yield f"+++ {tofile}\n"
        first, last = group[0], group[-1]
        yield f"@@ -{_range(first[1], last[2])} +{_range(first[3], last[4])} @@\n"
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for line in a[i1:i2]:
                    yield " " + line
                continue
            if tag in ("replace", "delete"):
                for line in a[i1:i2]:
                    yield "-" + line
            if tag in ("replace", "insert"):
                for line in b[j1:j2]:
                    yield "+" + line


def _range(start: int, stop: int) -> str:
    """Hunk range as difflib writes it."""
    beginning = start + 1
    length = stop - start
    if length == 1:
        return str(beginning)
    if not length:
        beginning -= 1
    return f"{beginning},{length}"


# --------------------------------------------------------------------------- matching


def _matching_blocks(a: list[int], b: list[int], autojunk: bool) -> list[tuple[int, int, int]]:
    """Sorted, non-adjacent ``(i, j, size)`` equal runs, ending with ``(len a, len b, 0)``."""
    blocks: list[tuple[int, int, int]] = []
    regions = [(0, len(a), 0, len(b))]
    while regions:
        alo, ahi, blo, bhi = regions.pop()

        start = alo
        while alo < ahi and blo < bhi and a[alo] == b[blo]:
            alo += 1
            blo += 1
        if alo > start:
            blocks.append((start, blo - (alo - start), alo - start))
        end = ahi
        while alo < ahi and blo < bhi and a[ahi - 1] == b[bhi - 1]:
            ahi -= 1
            bhi -= 1
        if ahi < end:
            blocks.append((ahi, bhi, end - ahi))
        if alo >= ahi or blo >= bhi:
            continue

        if (ahi - alo) * (bhi - blo) <= SMALL:
            matcher = difflib.SequenceMatcher(None, a[alo:ahi], b[blo:bhi], autojunk=autojunk)
            blocks.extend((alo + i, blo + j, k) for i, j, k in matcher.get_matching_blocks() if k)
            continue

        anchors = _anchors(a, alo, ahi, b, blo, bhi)
        if not anchors:
            continue  # nothing usable in common: one replacement
        pi, pj = alo, blo
        for i, j in anchors:
            blocks.append((i, j, 1))
            if i > pi or j > pj:
                regions.append((pi, i, pj, j))
            pi, pj = i + 1, j + 1
        if pi < ahi or pj < bhi:
            regions.append((pi, ahi, pj, bhi))

    blocks.sort()
    merged: list[tuple[int, int, int]] = []
    for i, j, k in blocks:
        if merged:
            pi, pj, pk = merged[-1]
            if pi + pk == i and pj + pk == j:
                merged[-1] = (pi, pj, pk + k)
                continue
        merged.append((i, j, k))
    merged.append((len(a), len(b), 0))
    return merged


def _anchors(
    a: list[int], alo: int, ahi: int, b: list[int], blo: int, bhi: int
) -> list[tuple[int, int]]:
    """Longest chain of rare lines common to both regions, as ``(i, j)`` pairs.

    A line is usable when it occurs equally often (at most ``MAX_COUNT`` times) in
    both regions; its k-th occurrence in ``a`` pairs with its k-th in ``b``. Both
    sides are stably sorted by value, which lines those occurrences up index by
    index, so every step here runs in C.
    """
    count_a = Counter(a[alo:ahi])
    count_b = Counter(b[blo:bhi])
    get_b = count_b.get
    rare = {v for v, n in count_a.items() if n <= MAX_COUNT and get_b(v) == n}
    if not rare:
        return []
    ia = [i for i in range(alo, ahi) if a[i] in rare]
    ib = [j for j in range(blo, bhi) if b[j] in rare]
    by_value = sorted(ia, key=a.__getitem__)
    ib.sort(key=b.__getitem__)
    js = list(map(dict(zip(by_value, ib, strict=True)).__getitem__, ia))
    if js == sorted(js):  # the usual case: nothing moved, every pair is in the chain
        return list(zip(ia, js, strict=True))
    return _longest_increasing(list(zip(ia, js, strict=True)))


def _longest_increasing(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Longest subsequence of ``pairs`` (sorted by ``i``) whose ``j`` strictly increases."""
    tails: list[int] = []  # smallest j ending a chain of each length
    tail_at: list[int] = []  # index in pairs of that chain end
    back: list[int] = [-1] * len(pairs)
    for n, (_, j) in enumerate(pairs):
        k = bisect_left(tails, j)
        if k == len(tails):
            tails.append(j)
            tail_at.append(n)
        else:
            tails[k] = j
            tail_at[k] = n
        back[n] = tail_at[k - 1] if k else -1
    out: list[tuple[int, int]] = []
    n = tail_at[-1] if tail_at else -1
    while n >= 0:
        out.append(pairs[n])
        n = back[n]
    out.reverse()
    return out


def _opcodes_from_blocks(blocks: list[tuple[int, int, int]]) -> list[Opcode]:
    """``SequenceMatcher.get_opcodes`` from matching blocks."""
    out: list[Opcode] = []
    i = j = 0
    for ai, bj, size in blocks:
        tag: Tag | None = None
        if i < ai and j < bj:
            tag = "replace"
        elif i < ai:
            tag = "delete"
        elif j < bj:
            tag = "insert"
        if tag is not None:
            out.append((tag, i, ai, j, bj))
        i, j = ai + size, bj + size
        if size:
            out.append(("equal", ai, i, bj, j))
    return out
