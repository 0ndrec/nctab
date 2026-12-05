"""Program model (goal.md §6.1).

Design notes
------------
* A ``Line`` is a sequence of *tokens*. Every byte of the source line lives in
  exactly one token, so ``"".join(t.text for t in tokens)`` reproduces the
  original text. This is what guarantees byte-for-byte roundtrip for lines an
  operation does not touch, and lets an operation replace a single word without
  disturbing spacing, case or neighbouring tokens.
* Numbers are ``Decimal`` — never ``float``. ``Decimal("0.0130")`` keeps its
  exponent, which is how *preserve-original* formatting knows the source had four
  fractional digits.
* Lines and words are immutable. Operations produce new ``Line`` objects and a
  new ``Program``; the input is never mutated.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from itertools import chain
from typing import Literal, Protocol, overload

# --------------------------------------------------------------------------- tokens


@dataclass(frozen=True, slots=True)
class Word:
    """An address letter plus its value, e.g. ``X-0.0130``.

    ``addr`` is normalised to upper case; ``text`` is the exact source text
    (including the original case of the letter and the number as written).
    ``value`` is ``Decimal`` for numeric words and ``str`` for macro
    expressions such as ``#100`` or ``[#1+2.5]``.
    """

    addr: str
    value: Decimal | str
    text: str

    @property
    def is_numeric(self) -> bool:
        return isinstance(self.value, Decimal)

    @property
    def number(self) -> Decimal:
        """Numeric value; raises ``TypeError`` for macro words."""
        if not isinstance(self.value, Decimal):
            raise TypeError(f"word {self.text!r} is not numeric")
        return self.value

    @property
    def value_text(self) -> str:
        """The source text after the address letter."""
        return self.text[1:]


TextKind = Literal["space", "comment", "skip", "percent", "macro", "other"]


@dataclass(frozen=True, slots=True)
class Text:
    """Any non-word token: whitespace, comment, block-skip, ``%``, macro, garbage."""

    kind: TextKind
    text: str


Token = Word | Text


# --------------------------------------------------------------------------- line


class LineKind(StrEnum):
    HEADER = "header"  # % delimiter or O-number line
    MOTION = "motion"  # has axis words or G00–G03
    PREP = "prep"  # G words only (G17, G90, G54 …)
    MCODE = "mcode"  # M words without motion
    OTHER = "other"  # F/S/T/D/H only, macro, unknown
    BLANK = "blank"
    COMMENT = "comment"


@dataclass(frozen=True, slots=True)
class Line:
    index: int
    tokens: tuple[Token, ...]
    eol: str  # "\n", "\r\n" or "" for a final line without newline
    kind: LineKind
    block_number: int | None = None
    skipped: bool = False
    _words: tuple[Word, ...] | None = field(default=None, init=False, repr=False, compare=False)

    # -- derived views -------------------------------------------------------

    @property
    def raw(self) -> str:
        """Source text of the line without the line terminator."""
        return "".join(t.text for t in self.tokens)

    @property
    def words(self) -> tuple[Word, ...]:
        """All address words except the block number (computed once per line)."""
        words = self._words
        if words is None:
            words = tuple(t for t in self.tokens if isinstance(t, Word) and t.addr != "N")
            object.__setattr__(self, "_words", words)
        return words

    @property
    def comment(self) -> str | None:
        parts = [t.text for t in self.tokens if isinstance(t, Text) and t.kind == "comment"]
        return " ".join(parts) if parts else None

    def word(self, addr: str) -> Word | None:
        """First word with the given address, or ``None``."""
        addr = addr.upper()
        for t in self.tokens:
            if isinstance(t, Word) and t.addr == addr:
                return t
        return None

    def has(self, addr: str) -> bool:
        return self.word(addr) is not None

    # -- immutable updates ---------------------------------------------------

    def with_tokens(self, tokens: tuple[Token, ...], **changes: object) -> Line:
        return replace(self, tokens=tokens, **changes)  # type: ignore[arg-type]

    def replace_token(self, old: Token, new: Token) -> Line:
        """Return a copy with ``old`` (the first token that *is* it) swapped for ``new``.

        Tokens are interned, so one object can sit in a line twice (``X1. X1.``);
        only the first occurrence is replaced.
        """
        toks = list(self.tokens)
        for i, t in enumerate(toks):
            if t is old:
                toks[i] = new
                break
        return replace(self, tokens=tuple(toks))


# --------------------------------------------------------------------------- program


@dataclass(frozen=True, slots=True)
class ParseIssue:
    """A problem noticed while tokenising. Reported by ``check``."""

    line: int
    code: str
    message: str


class LineParser(Protocol):
    """Turns one line of source text into a ``Line`` (see ``nctab.core.parse``)."""

    def line(self, raw: str, eol: str, index: int) -> Line: ...

    def issues(self, raw: str, index: int) -> list[ParseIssue]: ...


class Program:
    """An NC program: the text of its lines, parsed on demand.

    Only the source text of each line is stored. ``program.lines[i]`` tokenises
    line ``i`` when it is asked for, through the profile's memoising parser, so a
    program costs about as much memory as its text however long it is, and lines
    that repeat (CAM output repeats a lot) are tokenised once. A ``Line`` is
    therefore a value: two reads of the same line give equal, not identical, objects.

    A program is immutable. ``with_changes`` / ``with_lines`` build a new one and
    share every untouched line's text with the original.
    """

    __slots__ = ("_eol", "_issues", "_parser", "_raw", "bom", "encoding")

    def __init__(
        self,
        raw: list[str],
        eol: list[str],
        parser: LineParser,
        *,
        encoding: str = "utf-8",
        bom: bool = False,
    ) -> None:
        if len(raw) != len(eol):
            raise ValueError("raw and eol must have the same length")
        self._raw = raw
        self._eol = eol
        self._parser = parser
        self._issues: list[ParseIssue] | None = None
        self.encoding = encoding
        self.bom = bom

    # -- sequence of lines ----------------------------------------------------

    def __len__(self) -> int:
        return len(self._raw)

    def __iter__(self) -> Iterator[Line]:
        line = self._parser.line
        for index, (raw, eol) in enumerate(zip(self._raw, self._eol, strict=True)):
            yield line(raw, eol, index)

    def __getitem__(self, index: int) -> Line:
        n = len(self._raw)
        if index < 0:
            index += n
        if not 0 <= index < n:
            raise IndexError("program line index out of range")
        return self._parser.line(self._raw[index], self._eol[index], index)

    @property
    def lines(self) -> Lines:
        """The lines as a read-only sequence; each one is parsed when it is read."""
        return Lines(self)

    @property
    def raw_lines(self) -> Sequence[str]:
        """Source text of every line, without terminators. Do not modify."""
        return self._raw

    @property
    def eols(self) -> Sequence[str]:
        """Line terminator of every line (``""`` for a last line without one)."""
        return self._eol

    @property
    def parser(self) -> LineParser:
        return self._parser

    @property
    def text(self) -> str:
        return "".join(chain.from_iterable(zip(self._raw, self._eol, strict=True)))

    @property
    def issues(self) -> list[ParseIssue]:
        """Every tokeniser problem in the program, in line order (computed once)."""
        if self._issues is None:
            found = self._parser.issues
            self._issues = [
                issue for index, raw in enumerate(self._raw) for issue in found(raw, index)
            ]
        return self._issues

    # -- derived programs -----------------------------------------------------

    def _derive(self, raw: list[str], eol: list[str]) -> Program:
        return Program(raw, eol, self._parser, encoding=self.encoding, bom=self.bom)

    def with_changes(self, changes: Mapping[int, Line]) -> Program:
        """A copy with the lines at the given indices replaced; nothing else is re-read."""
        if not changes:
            return self
        raw, eol = list(self._raw), list(self._eol)
        for index, line in changes.items():
            raw[index] = line.raw
            eol[index] = line.eol
        return self._derive(raw, eol)

    def with_raw_changes(self, changes: Mapping[int, str]) -> Program:
        """A copy with the text of the lines at the given indices replaced (terminators kept)."""
        if not changes:
            return self
        raw = list(self._raw)
        for index, text in changes.items():
            raw[index] = text
        return self._derive(raw, self._eol)

    def with_lines(self, lines: Iterable[Line]) -> Program:
        """A program made of these lines, in this order (lines may be added or dropped)."""
        raw: list[str] = []
        eol: list[str] = []
        for line in lines:
            raw.append(line.raw)
            eol.append(line.eol)
        return self._derive(raw, eol)

    def with_text_lines(self, raw: list[str], eol: list[str]) -> Program:
        """A program made of these source lines, parsed the same way as this one."""
        return self._derive(raw, eol)


class Lines(Sequence[Line]):
    """``program.lines``: a view that parses each line as it is read."""

    __slots__ = ("_program",)

    def __init__(self, program: Program) -> None:
        self._program = program

    def __len__(self) -> int:
        return len(self._program)

    def __iter__(self) -> Iterator[Line]:
        return iter(self._program)

    @overload
    def __getitem__(self, index: int) -> Line: ...
    @overload
    def __getitem__(self, index: slice) -> list[Line]: ...
    def __getitem__(self, index: int | slice) -> Line | list[Line]:
        program = self._program
        if isinstance(index, slice):
            return [program[i] for i in range(*index.indices(len(program)))]
        return program[index]
