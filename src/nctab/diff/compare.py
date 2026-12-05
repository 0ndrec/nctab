"""Unified and side-by-side diff over normalised NC text (goal.md §6.4)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict

from nctab.core.model import Program
from nctab.diff.normalize import DiffOptions, comparable
from nctab.diff.seq import Opcode, grouped, opcodes
from nctab.profiles.loader import Profile

OpKind = Literal["equal", "replace", "delete", "insert"]


@dataclass(frozen=True, slots=True)
class Row:
    """One side-by-side row. ``None`` means the side has no line here."""

    kind: OpKind
    left_line: int | None  # 1-based original line number
    right_line: int | None
    left: str | None  # original raw text
    right: str | None


class Hunk(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: OpKind
    a_start: int
    """1-based line number in A; for a pure insert, the line it comes after."""
    a_len: int
    b_start: int
    b_len: int
    a_lines: list[str] = []
    b_lines: list[str] = []


class DiffReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: int = 1
    a: str | None = None
    b: str | None = None
    profile: str
    identical: bool
    hunks: list[Hunk]
    added: int
    removed: int
    changed: int


@dataclass(slots=True)
class DiffResult:
    hunks: list[Hunk] = field(default_factory=list)
    opcodes: list[Opcode] = field(default_factory=list)
    """Edit script over the normalised lines (indices into ``a_map`` / ``b_map``)."""
    a: Program | None = None
    b: Program | None = None
    a_map: list[int] = field(default_factory=list)
    b_map: list[int] = field(default_factory=list)

    @property
    def identical(self) -> bool:
        return not self.hunks

    def counts(self) -> tuple[int, int, int]:
        added = sum(h.b_len for h in self.hunks if h.kind == "insert")
        removed = sum(h.a_len for h in self.hunks if h.kind == "delete")
        changed = sum(max(h.a_len, h.b_len) for h in self.hunks if h.kind == "replace")
        return added, removed, changed

    @property
    def rows(self) -> list[Row]:
        """Side-by-side rows, built on demand (one per line of the longer side)."""
        return list(self.iter_rows())

    def iter_rows(self) -> Iterator[Row]:
        a, b = self.a, self.b
        if a is None or b is None:
            return
        a_raw, b_raw = a.raw_lines, b.raw_lines
        a_map, b_map = self.a_map, self.b_map
        for kind, i1, i2, j1, j2 in self.opcodes:
            a_idx = a_map[i1:i2]
            b_idx = b_map[j1:j2]
            if kind == "equal":
                for ai, bi in zip(a_idx, b_idx, strict=True):
                    yield Row("equal", ai + 1, bi + 1, a_raw[ai], b_raw[bi])
                continue
            for n in range(max(len(a_idx), len(b_idx))):
                ai = a_idx[n] if n < len(a_idx) else None
                bi = b_idx[n] if n < len(b_idx) else None
                yield Row(
                    kind,
                    None if ai is None else ai + 1,
                    None if bi is None else bi + 1,
                    None if ai is None else a_raw[ai],
                    None if bi is None else b_raw[bi],
                )


def diff_programs(
    a: Program, b: Program, profile: Profile, opts: DiffOptions | None = None
) -> DiffResult:
    opts = opts or DiffOptions()
    a_norm, a_map = comparable(a, profile, opts)
    b_norm, b_map = comparable(b, profile, opts)
    codes = opcodes(a_norm, b_norm)
    result = DiffResult(opcodes=codes, a=a, b=b, a_map=a_map, b_map=b_map)
    a_raw, b_raw = a.raw_lines, b.raw_lines

    for kind, i1, i2, j1, j2 in codes:
        if kind == "equal":
            continue
        a_idx = a_map[i1:i2]
        b_idx = b_map[j1:j2]
        result.hunks.append(
            Hunk(
                kind=kind,
                a_start=(a_idx[0] + 1) if a_idx else (a_map[i1 - 1] + 2 if i1 else 1),
                a_len=len(a_idx),
                b_start=(b_idx[0] + 1) if b_idx else (b_map[j1 - 1] + 2 if j1 else 1),
                b_len=len(b_idx),
                a_lines=[a_raw[i] for i in a_idx],
                b_lines=[b_raw[i] for i in b_idx],
            )
        )
    return result


def unified(
    a: Program,
    b: Program,
    profile: Profile,
    opts: DiffOptions | None = None,
    *,
    a_name: str = "a",
    b_name: str = "b",
    context: int = 3,
    result: DiffResult | None = None,
) -> str:
    """Unified diff of the *original* text, aligned by the normalised comparison.

    Pass the ``result`` of ``diff_programs`` for the same inputs to skip comparing again.
    """
    if result is None or result.a is not a or result.b is not b:
        result = diff_programs(a, b, profile, opts)
    a_map, b_map = result.a_map, result.b_map
    a_raw, b_raw = a.raw_lines, b.raw_lines

    out: list[str] = []
    groups = list(grouped(result.opcodes, context))
    if not groups or result.identical:
        return ""
    out.append(f"--- {a_name}\n")
    out.append(f"+++ {b_name}\n")
    for group in groups:
        i1, i2 = group[0][1], group[-1][2]
        j1, j2 = group[0][3], group[-1][4]
        a_first = (a_map[i1] + 1) if i1 < len(a_map) else len(a)
        b_first = (b_map[j1] + 1) if j1 < len(b_map) else len(b)
        out.append(f"@@ -{a_first},{i2 - i1} +{b_first},{j2 - j1} @@\n")
        for kind, k1, k2, l1, l2 in group:
            if kind == "equal":
                out.extend(" " + a_raw[i] + "\n" for i in a_map[k1:k2])
                continue
            out.extend("-" + a_raw[i] + "\n" for i in a_map[k1:k2])
            out.extend("+" + b_raw[i] + "\n" for i in b_map[l1:l2])
    return "".join(out)


def build_report(
    a: Program,
    b: Program,
    profile: Profile,
    opts: DiffOptions | None = None,
    *,
    a_name: str | None = None,
    b_name: str | None = None,
    result: DiffResult | None = None,
) -> DiffReport:
    if result is None or result.a is not a or result.b is not b:
        result = diff_programs(a, b, profile, opts)
    added, removed, changed = result.counts()
    return DiffReport(
        a=a_name,
        b=b_name,
        profile=profile.id,
        identical=result.identical,
        hunks=result.hunks,
        added=added,
        removed=removed,
        changed=changed,
    )
