"""Syntax and light-semantic checks (goal.md §6.3).

Each rule is a class registered in ``RULES``. The driver walks the program once
and shows every rule each line state in order (``Rule.line``), then calls
``Rule.end`` with the last one, so checking a program of any length keeps only
the rules' own small state in memory. Rules never modify the program and never
raise: anything they cannot judge is left alone. Adding a rule means appending a
class to ``RULES`` and giving it a new stable ``code``.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from nctab.check.model import Diagnostic, Severity
from nctab.core.model import LineKind, Program
from nctab.core.state import CANNED_CYCLES, LineState, g_int, iter_states
from nctab.geom.arc import center_from_ijk, center_from_r, radius_mismatch
from nctab.profiles.loader import Profile

DEFAULT_ARC_TOLERANCE = Decimal("0.001")

Found = list[Diagnostic] | None


@dataclass(frozen=True, slots=True)
class Context:
    program: Program
    profile: Profile
    arc_tolerance: Decimal = DEFAULT_ARC_TOLERANCE

    def diag(self, ls: LineState | None, severity: Severity, code: str, message: str) -> Diagnostic:
        if ls is None:
            return Diagnostic(line=0, severity=severity, code=code, message=message)
        return Diagnostic(
            line=ls.line.index + 1,
            severity=severity,
            code=code,
            message=message,
            block=ls.line.block_number,
            text=ls.line.raw,
        )


class Rule:
    """One check. ``line`` sees each line state in program order and returns what it
    found there (or ``None``); ``end`` runs once after the last line. A rule that
    has seen enough sets ``done`` and is not shown further lines."""

    done: bool = False

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx

    def line(self, ls: LineState) -> Found:
        return None

    def end(self, last: LineState | None) -> Found:
        return None


RULES: list[type[Rule]] = []


def rule(cls: type[Rule]) -> type[Rule]:
    RULES.append(cls)
    return cls


def _g_codes(ls: LineState) -> set[int | None]:
    return {g_int(w) for w in ls.line.words if w.addr == "G"}


def _has_m(ls: LineState, codes: tuple[int, ...]) -> bool:
    return any(g_int(w) in codes for w in ls.line.words if w.addr == "M")


# --------------------------------------------------------------------------- syntax

_ISSUE_SEVERITY: dict[str, Severity] = {
    "unclosed-comment": "error",
    "word-no-value": "error",
    "bad-macro": "error",
    "unexpected-char": "warning",
}


@rule
class ParseIssues(Rule):
    """Problems the tokeniser recorded: unclosed comments, stray characters, bare letters."""

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._issues = ctx.program.parser.issues
        self._raw = ctx.program.raw_lines

    def line(self, ls: LineState) -> Found:
        index = ls.line.index
        issues = self._issues(self._raw[index], index)
        if not issues:
            return None
        return [
            self.ctx.diag(ls, _ISSUE_SEVERITY.get(i.code, "warning"), i.code, i.message)
            for i in issues
        ]


@rule
class DuplicateAddress(Rule):
    """Two words with the same address in one block (``X1. X2.``) — v1 does not support it."""

    def line(self, ls: LineState) -> Found:
        words = ls.line.words
        if len(words) < 2:
            return None
        seen: dict[str, int] = {}
        for w in words:
            if w.addr not in ("G", "M"):
                seen[w.addr] = seen.get(w.addr, 0) + 1
        return [
            self.ctx.diag(ls, "error", "duplicate-address", f"address {addr} appears {n} times")
            for addr, n in seen.items()
            if n > 1
        ] or None


@rule
class UnknownCode(Rule):
    """G or M code the profile's dictionary does not list."""

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        profile = ctx.profile
        self.done = not profile.gcodes and not profile.mcodes

    def line(self, ls: LineState) -> Found:
        profile = self.ctx.profile
        out: list[Diagnostic] = []
        for w in ls.line.words:
            if w.addr not in ("G", "M") or not isinstance(w.value, Decimal):
                continue
            table = profile.gcodes if w.addr == "G" else profile.mcodes
            if not table:
                continue
            code = g_int(w)
            keys = (
                {f"{w.addr}{code:02d}", f"{w.addr}{code}"}
                if code is not None
                else {f"{w.addr}{w.value.normalize():f}"}
            )
            if not (keys & table.keys()):
                out.append(
                    self.ctx.diag(
                        ls, "warning", "unknown-code", f"{w.text} is not in profile {profile.id}"
                    )
                )
        return out or None


# --------------------------------------------------------------------------- semantics


@rule
class CompWithoutOffset(Rule):
    """G41/G42 turned on without a D word, here or already modal."""

    def line(self, ls: LineState) -> Found:
        if not (_g_codes(ls) & {41, 42}):
            return None
        d_addr = self.ctx.profile.radius_comp
        if ls.line.has(d_addr) or ls.state.d is not None:
            return None
        return [
            self.ctx.diag(
                ls, "warning", "comp-without-offset", f"cutter compensation without a {d_addr} word"
            )
        ]


@rule
class LengthCompWithoutOffset(Rule):
    """G43/G44 without an H word."""

    def line(self, ls: LineState) -> Found:
        h_addr = self.ctx.profile.length_comp
        if not (_g_codes(ls) & {43, 44}) or ls.line.has(h_addr):
            return None
        return [
            self.ctx.diag(
                ls, "warning", "length-comp-without-offset", f"G43/G44 without an {h_addr} word"
            )
        ]


@rule
class CuttingWithoutSpindle(Rule):
    """The first feed move happens while the spindle is off."""

    def line(self, ls: LineState) -> Found:
        if not ls.is_motion or ls.state.motion == 0:
            return None
        self.done = True  # only the first feed move matters
        if ls.state.spindle != "off":
            return None
        return [
            self.ctx.diag(
                ls,
                "warning",
                "cutting-without-spindle",
                "feed move before M03/M04 starts the spindle",
            )
        ]


@rule
class SpeedWithoutSpindle(Rule):
    """An S word with no M03/M04 anywhere before the first cut."""

    def line(self, ls: LineState) -> Found:
        s_addr = self.ctx.profile.spindle
        if not ls.line.has(s_addr) or ls.state.spindle != "off" or _has_m(ls, (3, 4)):
            return None
        return [
            self.ctx.diag(
                ls, "info", "speed-without-spindle", f"{s_addr} word without M03/M04 on the block"
            )
        ]


@rule
class IncrementalNotRestored(Rule):
    """Program ends while still in G91."""

    done = True  # judged at the end only

    def end(self, last: LineState | None) -> Found:
        if last is None or not last.state.incremental:
            return None
        profile = self.ctx.profile
        return [
            self.ctx.diag(
                last,
                "warning",
                "incremental-not-restored",
                f"program ends in {profile.incremental} ({profile.absolute} is never restored)",
            )
        ]


@rule
class FeedMissing(Rule):
    """A G01/G02/G03 move with no feed rate in effect."""

    def line(self, ls: LineState) -> Found:
        if not ls.is_motion or ls.state.motion not in (1, 2, 3):
            return None
        self.done = True  # the first feed move decides
        if ls.state.feed is not None:
            return None
        return [self.ctx.diag(ls, "error", "feed-missing", "feed move with no F word in effect")]


@rule
class ToolNotChanged(Rule):
    """A T word that is never followed by M06 before the next motion.

    Only for dialects that actually use M06: on a lathe ``T0101`` selects the
    tool and its offset on its own.
    """

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self.done = not any("M06" in p.upper() for p in ctx.profile.toolchange_patterns)
        self._pending: LineState | None = None

    def line(self, ls: LineState) -> Found:
        if _has_m(ls, (6,)):
            self._pending = None
            return None
        if ls.line.has(self.ctx.profile.tool_word):
            self._pending = ls
            return None
        pending = self._pending
        if pending is not None and ls.is_motion:
            self._pending = None
            return [
                self.ctx.diag(
                    pending, "info", "tool-not-changed", "T word without M06 before the next motion"
                )
            ]
        return None


@rule
class MissingProgramEnd(Rule):
    """No M02/M30 anywhere."""

    def line(self, ls: LineState) -> Found:
        if _has_m(ls, (2, 30)):
            self.done = True
        return None

    def end(self, last: LineState | None) -> Found:
        if self.done:
            return None
        return [
            self.ctx.diag(None, "warning", "missing-program-end", "no M02 or M30 in the program")
        ]


@rule
class MissingDelimiter(Rule):
    """Fanuc-style dialects expect the program to be wrapped in ``%`` (goal.md §14)."""

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        delimiters = ctx.profile.program_delimiters
        self._delim = delimiters[0] if delimiters else ""
        self._found = not delimiters
        self.done = self._found

    def line(self, ls: LineState) -> Found:
        if ls.line.kind is LineKind.HEADER and self._delim in ls.line.raw:
            self._found = self.done = True
        return None

    def end(self, last: LineState | None) -> Found:
        if self._found:
            return None
        return [
            self.ctx.diag(
                None, "warning", "missing-delimiter", f"program has no {self._delim} delimiter line"
            )
        ]


# --------------------------------------------------------------------------- arcs

_CENTER = {"X": "I", "Y": "J", "Z": "K"}


@rule
class ArcProblems(Rule):
    """R together with IJK, an arc with neither, or a centre the endpoints disagree with."""

    def line(self, ls: LineState) -> Found:
        state = ls.state
        if not state.is_arc or ls.line.kind is not LineKind.MOTION:
            return None
        ctx = self.ctx
        line = ls.line
        u, v = state.plane[0], state.plane[1]
        i_addr = _CENTER.get(u)
        j_addr = _CENTER.get(v)
        wr = line.word("R")
        wi = line.word(i_addr) if i_addr else None
        wj = line.word(j_addr) if j_addr else None

        if wr is not None and (wi is not None or wj is not None):
            return [ctx.diag(ls, "error", "arc-r-and-ijk", "arc gives both R and I/J/K")]
        if wr is None and wi is None and wj is None:
            return [ctx.diag(ls, "error", "arc-no-center", "arc has neither R nor I/J/K")]

        su, sv = state.start.get(u), state.start.get(v)
        eu, ev = state.position.get(u), state.position.get(v)
        if None in (su, sv, eu, ev):
            return None
        assert su is not None and sv is not None and eu is not None and ev is not None

        if wr is not None and wr.is_numeric:
            if su == eu and sv == ev:
                return [
                    ctx.diag(
                        ls,
                        "error",
                        "arc-r-full-circle",
                        "R cannot describe a full circle; use I/J/K",
                    )
                ]
            if center_from_r(su, sv, eu, ev, wr.number, state.motion == 2) is None:
                return [
                    ctx.diag(ls, "error", "arc-r-too-small", f"chord is longer than 2*{wr.text}")
                ]
            return None

        if (wi is None or wi.is_numeric) and (wj is None or wj.is_numeric):
            i = wi.number if wi is not None else Decimal(0)
            j = wj.number if wj is not None else Decimal(0)
            if ctx.profile.arc_center_absolute:
                cu, cv = i, j
            else:
                cu, cv = center_from_ijk(su, sv, i, j)
            delta = radius_mismatch(su, sv, eu, ev, cu, cv)
            if delta > ctx.arc_tolerance:
                return [
                    ctx.diag(
                        ls,
                        "error",
                        "arc-radius-mismatch",
                        f"start and end radii differ by {delta:.4f}",
                    )
                ]
        return None


@rule
class CycleWithoutCancel(Rule):
    """A canned cycle that is still active at the end of the program."""

    done = True  # judged at the end only

    def end(self, last: LineState | None) -> Found:
        if last is None or last.state.motion not in CANNED_CYCLES:
            return None
        return [
            self.ctx.diag(
                last,
                "warning",
                "cycle-without-cancel",
                f"canned cycle G{last.state.motion} is never cancelled by G80",
            )
        ]


# --------------------------------------------------------------------------- driver


def check_program(
    program: Program,
    profile: Profile,
    *,
    arc_tolerance: Decimal = DEFAULT_ARC_TOLERANCE,
) -> list[Diagnostic]:
    """Run every rule over the program in a single pass.

    Diagnostics come back grouped by rule, in ``RULES`` order, each group in line order.
    """
    ctx = Context(program, profile, arc_tolerance)
    rules = [cls(ctx) for cls in RULES]
    found: list[list[Diagnostic]] = [[] for _ in rules]
    live = [(r, found[i]) for i, r in enumerate(rules) if not r.done]
    last: LineState | None = None
    for ls in iter_states(program, profile):
        last = ls
        retire = False
        for r, bucket in live:
            if r.done:
                retire = True
                continue
            out = r.line(ls)
            if out:
                bucket.extend(out)
        if retire:
            live = [(r, b) for r, b in live if not r.done]
    for r, bucket in zip(rules, found, strict=True):
        out = r.end(last)
        if out:
            bucket.extend(out)
    return [d for bucket in found for d in bucket]


def rule_codes() -> list[str]:
    """Every code a rule can emit — for documentation and the ``--only`` filter."""
    return sorted(
        {
            "unclosed-comment",
            "word-no-value",
            "bad-macro",
            "unexpected-char",
            "duplicate-address",
            "unknown-code",
            "comp-without-offset",
            "length-comp-without-offset",
            "cutting-without-spindle",
            "speed-without-spindle",
            "incremental-not-restored",
            "feed-missing",
            "tool-not-changed",
            "missing-program-end",
            "missing-delimiter",
            "arc-r-and-ijk",
            "arc-no-center",
            "arc-r-full-circle",
            "arc-r-too-small",
            "arc-radius-mismatch",
            "cycle-without-cancel",
        }
    )
