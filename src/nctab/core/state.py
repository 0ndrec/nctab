"""Modal state tracking (goal.md §6.1 «Модальное состояние»).

``iter_states`` walks a program from the top and yields, for every line, the
state *effective for that line*: G/M/T/F/S words of the line are applied first
(Fanuc semantics — ``G91`` on a block applies to that block), then the axis
position is advanced by the line's motion.

This is analysis only. Operations use it to decide, e.g., whether an ``X`` word
is absolute or incremental and which plane an arc lies in. Nothing here writes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

from nctab.core.model import Line, LineKind, Program, Word
from nctab.profiles.loader import Profile

MOTION_CODES = frozenset({0, 1, 2, 3})
CANNED_CYCLES = frozenset({73, 74, 76, 81, 82, 83, 84, 85, 86, 87, 88, 89})
_HOME_CODES = frozenset({28, 30, 53})
# M05 stop, M19 orientation, M02/M30 program end: the spindle is not turning after any of them
_SPINDLE_STOP_CODES = frozenset({2, 5, 19, 30})

Spindle = Literal["cw", "ccw", "off"]


def g_int(word: Word) -> int | None:
    """Integer G/M number for ``G01`` / ``G1`` / ``G54``; ``None`` for ``G54.1`` or macros."""
    if not isinstance(word.value, Decimal):
        return None
    if word.value != word.value.to_integral_value():
        return None
    return int(word.value)


@dataclass(frozen=True, slots=True)
class ModalState:
    motion: int | None = None  # 0–3, canned cycle code, or None
    absolute: bool = True
    plane: str = "XY"
    plane_code: int = 17
    comp: int = 40
    units: Literal["mm", "inch"] | None = None
    feed_mode: int = 94
    tool: int | None = None
    d: int | None = None
    h: int | None = None
    feed: Decimal | None = None
    speed: Decimal | None = None
    spindle: Spindle = "off"
    coolant: bool = False
    # absolute position per axis; None = unknown (e.g. after G28)
    position: dict[str, Decimal | None] = field(default_factory=dict)
    # position before this line's motion
    start: dict[str, Decimal | None] = field(default_factory=dict)

    @property
    def incremental(self) -> bool:
        return not self.absolute

    @property
    def is_arc(self) -> bool:
        return self.motion in (2, 3)

    @property
    def plane_axes(self) -> tuple[str, str]:
        return self.plane[0], self.plane[1]

    @property
    def in_canned_cycle(self) -> bool:
        return self.motion in CANNED_CYCLES

    def pos(self, axis: str) -> Decimal | None:
        return self.position.get(axis)


@dataclass(frozen=True, slots=True)
class LineState:
    line: Line
    state: ModalState

    @property
    def is_motion(self) -> bool:
        """The line actually moves an axis (has axis words and a motion/cycle mode)."""
        return self.line.kind is LineKind.MOTION and self.state.motion is not None


def _initial(profile: Profile) -> ModalState:
    plane_code = 17
    plane = "XY"
    for code, axes in profile.planes.items():
        if code.upper() == "G17":
            plane, plane_code = axes, 17
            break
    return ModalState(
        plane=plane,
        plane_code=plane_code,
        position=dict.fromkeys(profile.axes),
        start=dict.fromkeys(profile.axes),
    )


def apply_line(state: ModalState, line: Line, profile: Profile) -> ModalState:
    """Return the state effective for ``line`` (words applied, position advanced).

    States are immutable and share what did not change: a line that moves no
    axis reuses the previous position mapping, and a line that changes nothing
    at all returns ``state`` itself, so walking a long program allocates little.
    """
    if line.kind in _INERT_KINDS:
        return _settled(state)

    words = line.words
    if not words:
        return _settled(state)

    motion = state.motion
    absolute = state.absolute
    plane, plane_code = state.plane, state.plane_code
    comp = state.comp
    units = state.units
    feed_mode = state.feed_mode
    tool, d, h = state.tool, state.d, state.h
    feed, speed = state.feed, state.speed
    spindle: Spindle = state.spindle
    coolant = state.coolant
    home = False
    axis_words: list[Word] = []
    axis_set = _axis_set(profile)
    planes = profile.planes
    tool_word, radius_comp, length_comp = (
        profile.tool_word,
        profile.radius_comp,
        profile.length_comp,
    )
    feed_word, spindle_word = profile.feed, profile.spindle

    for w in words:
        a = w.addr
        if a in axis_set:
            axis_words.append(w)
        elif a == "G":
            code = g_int(w)
            if code is None:
                continue
            if code in MOTION_CODES or code in CANNED_CYCLES:
                motion = code
            elif code == 80:
                motion = None
            elif f"G{code:02d}" in planes:
                plane = planes[f"G{code:02d}"]
                plane_code = code
            elif code == 90 and profile.absolute == "G90":
                absolute = True
            elif code == 91 and profile.incremental == "G91":
                absolute = False
            elif code in (40, 41, 42):
                comp = code
            elif code == 20:
                units = "inch"
            elif code == 21:
                units = "mm"
            elif code in (94, 95):
                feed_mode = code
            elif code in _HOME_CODES:
                home = True
        elif a == "M":
            code = g_int(w)
            if code == 3:
                spindle = "cw"
            elif code == 4:
                spindle = "ccw"
            elif code in _SPINDLE_STOP_CODES:
                spindle = "off"
            elif code in (7, 8):
                coolant = True
            elif code == 9:
                coolant = False
        elif a == tool_word:
            tool = g_int(w)
        elif a == radius_comp:
            d = g_int(w)
        elif a == length_comp:
            h = g_int(w)
        elif a == feed_word and isinstance(w.value, Decimal):
            feed = w.value
        elif a == spindle_word and isinstance(w.value, Decimal):
            speed = w.value

    start = state.position
    position = start
    if axis_words:
        position = dict(start)
        for w in axis_words:
            if not isinstance(w.value, Decimal):
                position[w.addr] = None  # macro value: unknown
                continue
            if home:
                position[w.addr] = None  # reference return: destination unknown
            elif absolute:
                position[w.addr] = w.value
            else:
                cur = position.get(w.addr)
                position[w.addr] = cur + w.value if cur is not None else None
    elif state.start is start and (
        motion == state.motion
        and absolute == state.absolute
        and plane_code == state.plane_code
        and comp == state.comp
        and units == state.units
        and feed_mode == state.feed_mode
        and tool == state.tool
        and d == state.d
        and h == state.h
        and feed == state.feed
        and speed == state.speed
        and spindle == state.spindle
        and coolant == state.coolant
        and plane == state.plane
    ):
        return state  # nothing modal changed and nothing moved

    return ModalState(
        motion=motion,
        absolute=absolute,
        plane=plane,
        plane_code=plane_code,
        comp=comp,
        units=units,
        feed_mode=feed_mode,
        tool=tool,
        d=d,
        h=h,
        feed=feed,
        speed=speed,
        spindle=spindle,
        coolant=coolant,
        position=position,
        start=start,
    )


_INERT_KINDS = frozenset({LineKind.BLANK, LineKind.COMMENT, LineKind.HEADER})
_axis_sets: dict[int, tuple[Profile, frozenset[str]]] = {}


def _axis_set(profile: Profile) -> frozenset[str]:
    entry = _axis_sets.get(id(profile))
    if entry is None or entry[0] is not profile:
        entry = _axis_sets[id(profile)] = (profile, frozenset(profile.axes))
    return entry[1]


def _settled(state: ModalState) -> ModalState:
    """The state of a line that moves nothing: it starts where it ends."""
    if state.start is state.position:
        return state
    return replace(state, start=state.position)


def iter_states(program: Program, profile: Profile) -> Iterator[LineState]:
    state = _initial(profile)
    for line in program.lines:
        state = apply_line(state, line, profile)
        yield LineState(line, state)


def states(program: Program, profile: Profile) -> list[LineState]:
    return list(iter_states(program, profile))


def initial_state(profile: Profile) -> ModalState:
    """The state before the first line of a program."""
    return _initial(profile)


class StateIndex:
    """Modal state at any line of a changing document, without walking from the top.

    Keeps a snapshot of the state every ``stride`` lines. ``state_at(row)`` starts
    from the nearest snapshot at or above ``row``; ``invalidate(row)`` drops the
    snapshots an edit at ``row`` makes stale. Moving the cursor therefore costs at
    most ``stride`` lines, and an edit costs nothing until a state below it is asked for.
    """

    __slots__ = ("_profile", "_snapshots", "stride")

    def __init__(self, profile: Profile, *, stride: int = 256) -> None:
        self._profile = profile
        self.stride = stride
        self._snapshots: list[ModalState] = [_initial(profile)]
        """``_snapshots[k]`` is the state *before* line ``k * stride``."""

    def invalidate(self, row: int = 0) -> None:
        """Lines from ``row`` on changed: forget every snapshot that depends on them."""
        del self._snapshots[max(row, 0) // self.stride + 1 :]

    def state_at(self, row: int, line_at: Callable[[int], Line]) -> ModalState:
        """State effective for line ``row``; ``line_at(i)`` reads line ``i``."""
        stride = self.stride
        snapshots = self._snapshots
        profile = self._profile
        k = min(row // stride, len(snapshots) - 1)
        state = snapshots[k]
        i = k * stride
        while True:
            state = apply_line(state, line_at(i), profile)
            if i == row:
                return state
            i += 1
            if i % stride == 0 and i // stride == len(snapshots):
                snapshots.append(state)
