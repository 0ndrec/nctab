"""``stats``: program overview (goal.md §6.3).

Stage 0: counts, per-axis min/max, G/M histogram, tools, feeds, speeds.
Path-length estimates arrive with the modal-state engine in stage 1.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from nctab.core.model import LineKind, Program, Word
from nctab.core.state import LineState, ModalState, iter_states
from nctab.ops.path import PathMeter
from nctab.profiles.loader import Profile


class AxisRange(BaseModel):
    model_config = ConfigDict(frozen=True)

    min: Decimal
    max: Decimal

    @property
    def span(self) -> Decimal:
        return self.max - self.min


class PathStats(BaseModel):
    """Geometric path estimate. Not a cycle time: no kinematics, no acceleration."""

    model_config = ConfigDict(frozen=True)

    rapid: Decimal
    feed: Decimal
    arc: Decimal
    cutting: Decimal
    total: Decimal
    segments: int
    skipped: int


class Stats(BaseModel):
    """JSON-stable report. Field additions are allowed; renames are not."""

    model_config = ConfigDict(frozen=True)

    schema_version: int = 1
    file: str | None = None
    profile: str
    lines: int
    blocks: int = Field(description="lines that carry at least one word")
    motion_blocks: int
    comment_lines: int
    blank_lines: int
    skipped_blocks: int
    axes: dict[str, AxisRange]
    gcodes: dict[str, int]
    mcodes: dict[str, int]
    tools: list[int]
    path: PathStats | None = None
    feeds: list[Decimal]
    speeds: list[Decimal]
    parse_issues: int


def _code_key(word: Word) -> str | None:
    """``G1`` / ``G01`` → ``G01``; ``G54.1`` → ``G54.1``; macro values → ``None``."""
    if not isinstance(word.value, Decimal):
        return None
    v = word.value
    if v == v.to_integral_value():
        return f"{word.addr}{int(v):02d}"
    return f"{word.addr}{v.normalize():f}"


def compute_stats(
    program: Program, profile: Profile, *, file: str | None = None, path: bool = True
) -> Stats:
    """One pass over the program; memory does not grow with its length."""
    lo: dict[str, Decimal] = {}
    hi: dict[str, Decimal] = {}
    g: Counter[str] = Counter()
    m: Counter[str] = Counter()
    tools: set[int] = set()
    feeds: set[Decimal] = set()
    speeds: set[Decimal] = set()
    blocks = motion = comments = blanks = skipped = 0
    axis_set = frozenset(profile.axes)
    tool_word, feed_word, spindle_word = profile.tool_word, profile.feed, profile.spindle
    meter = PathMeter(profile) if path else None
    line_states = (
        iter_states(program, profile)
        if meter is not None
        else (LineState(line, _NO_STATE) for line in program)
    )

    for ls in line_states:
        line = ls.line
        if meter is not None:
            meter.add(ls)
        kind = line.kind
        if kind is LineKind.BLANK:
            blanks += 1
            continue
        if kind is LineKind.COMMENT:
            comments += 1
            continue
        words = line.words
        if not words:
            continue
        blocks += 1
        if line.skipped:
            skipped += 1
        if kind is LineKind.MOTION:
            motion += 1
        for w in words:
            v = w.value
            if not isinstance(v, Decimal):
                continue
            a = w.addr
            if a in axis_set:
                low = lo.get(a)
                if low is None:
                    lo[a] = hi[a] = v
                elif v < low:
                    lo[a] = v
                elif v > hi[a]:
                    hi[a] = v
            elif a == "G":
                key = _code_key(w)
                if key:
                    g[key] += 1
            elif a == "M":
                key = _code_key(w)
                if key:
                    m[key] += 1
            elif a == tool_word:
                if v == v.to_integral_value():
                    tools.add(int(v))
            elif a == feed_word:
                feeds.add(v)
            elif a == spindle_word:
                speeds.add(v)

    path_stats: PathStats | None = None
    if meter is not None:
        p = meter.result()
        path_stats = PathStats(
            rapid=p.rapid,
            feed=p.feed,
            arc=p.arc,
            cutting=p.cutting,
            total=p.total,
            segments=p.segments,
            skipped=p.skipped,
        )

    return Stats(
        file=file,
        profile=profile.id,
        lines=len(program),
        blocks=blocks,
        motion_blocks=motion,
        comment_lines=comments,
        blank_lines=blanks,
        skipped_blocks=skipped,
        axes={a: AxisRange(min=lo[a], max=hi[a]) for a in sorted(lo)},
        gcodes=dict(sorted(g.items())),
        mcodes=dict(sorted(m.items())),
        tools=sorted(tools),
        path=path_stats,
        feeds=sorted(feeds),
        speeds=sorted(speeds),
        parse_issues=len(program.issues),
    )


_NO_STATE = ModalState()
