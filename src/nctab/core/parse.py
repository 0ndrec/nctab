"""Tokeniser and parser for ISO / Fanuc-style NC text (goal.md §6.1).

The parser is deliberately dumb about semantics: it splits each line into
tokens that cover every source byte, classifies the line, and records anything
suspicious as a ``ParseIssue`` instead of raising. Modal-state analysis lives in
``nctab.core.state``; validation lives in ``nctab.check``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

from nctab.core.model import Line, LineKind, ParseIssue, Program, Text, Token, Word
from nctab.profiles.loader import Profile

_EOL = re.compile(r"\r\n|\n|\r")
_NUMBER = re.compile(r"\s*[+-]?(?:\d+\.?\d*|\.\d+)")
_MACRO_VAR = re.compile(r"#(?:\d+|\[)")
_MACRO_KEYWORD = re.compile(
    r"(?:IF|WHILE|GOTO|GO\s*TO|DO|END|THEN|ELSE)(?=[\d\[\s#]|$)", re.IGNORECASE
)
_MOTION_G = frozenset({0, 1, 2, 3})


def split_lines(text: str) -> list[tuple[str, str]]:
    """Split into ``(content, eol)`` pairs. Every byte is preserved.

    An empty string yields one empty line with an empty terminator, so the
    roundtrip of ``""`` is ``""``.
    """
    out: list[tuple[str, str]] = []
    start = 0
    for m in _EOL.finditer(text):
        out.append((text[start : m.start()], m.group()))
        start = m.end()
    if start < len(text) or not out:
        out.append((text[start:], ""))
    return out


def split_raw(text: str) -> tuple[list[str], list[str]]:
    """``split_lines`` as two parallel lists, ``(contents, eols)``.

    A file with one kind of line ending (nearly every file) is split by a single
    ``str.split`` in C; mixed endings take the general path.
    """
    cr = text.count("\r")
    lf = text.count("\n")
    crlf = text.count("\r\n") if cr and lf else 0
    if cr == 0 or lf == 0 or cr == lf == crlf:
        sep = "\r\n" if crlf else ("\r" if cr else "\n")
        raw = text.split(sep)
        if raw[-1] == "" and len(raw) > 1:
            raw.pop()  # text ends with a terminator: no empty line after it
            eol = [sep] * len(raw)
        else:
            eol = [sep] * len(raw)
            eol[-1] = ""
        return raw, eol
    pairs = split_lines(text)
    return [c for c, _ in pairs], [e for _, e in pairs]


def _match_brackets(text: str, i: int) -> int:
    """Return index just past the ``]`` matching ``text[i] == '['``; len(text) if unclosed."""
    depth = 0
    for j in range(i, len(text)):
        c = text[j]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(text)


def _scan_macro_expr(text: str, i: int, profile: Profile) -> int:
    """Consume a macro right-hand side up to a comment start or end of line."""
    j = i
    n = len(text)
    while j < n:
        c = text[j]
        if c == ";" and profile.semicolon_comments:
            break
        if c == "(" and profile.paren_comments:
            break
        if c == "[":
            j = _match_brackets(text, j)
            continue
        j += 1
    # trailing whitespace belongs to a space token
    while j > i and text[j - 1].isspace():
        j -= 1
    return j


def _tokenize_slow(
    text: str, profile: Profile, line_no: int = 0
) -> tuple[tuple[Token, ...], list[ParseIssue]]:
    """The reference tokeniser: character by character, handles every construct."""
    tokens: list[Token] = []
    issues: list[ParseIssue] = []
    i = 0
    n = len(text)
    seen_content = False  # anything except whitespace / skip already emitted

    def issue(code: str, msg: str) -> None:
        issues.append(ParseIssue(line_no, code, msg))

    while i < n:
        c = text[i]

        # whitespace
        if c.isspace():
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            tokens.append(Text("space", text[i:j]))
            i = j
            continue

        # ; comment to end of line
        if c == ";" and profile.semicolon_comments:
            tokens.append(Text("comment", text[i:]))
            break

        # ( ... ) comment
        if c == "(" and profile.paren_comments:
            close = text.find(")", i + 1)
            if close == -1:
                issue("unclosed-comment", "unclosed '(' comment")
                tokens.append(Text("comment", text[i:]))
                break
            tokens.append(Text("comment", text[i : close + 1]))
            i = close + 1
            seen_content = True
            continue

        # block skip: "/" or "/3" at the start of the block
        if c == profile.skip_address and not seen_content:
            j = i + 1
            if j < n and text[j].isdigit():
                j += 1
            tokens.append(Text("skip", text[i:j]))
            i = j
            continue

        # program delimiter
        if c in profile.program_delimiters:
            tokens.append(Text("percent", c))
            i += 1
            seen_content = True
            continue

        # macro statement: #100 = ...   or  #[#1+2] = ...
        if c == "#":
            m = _MACRO_VAR.match(text, i)
            if m is None:
                issue("bad-macro", "'#' not followed by a variable number")
                tokens.append(Text("other", c))
                i += 1
                continue
            j = _match_brackets(text, i + 1) if text[i + 1] == "[" else m.end()
            k = j
            while k < n and text[k].isspace():
                k += 1
            if k < n and text[k] == "=":
                j = _scan_macro_expr(text, k + 1, profile)
            tokens.append(Text("macro", text[i:j]))
            i = j
            seen_content = True
            continue

        # address letter
        if c.isalpha():
            kw = _MACRO_KEYWORD.match(text, i)
            if kw is not None and not _NUMBER.match(text, i + 1):
                j = _scan_macro_expr(text, kw.end(), profile)
                tokens.append(Text("macro", text[i:j]))
                i = j
                seen_content = True
                continue

            m = _NUMBER.match(text, i + 1)
            if m is not None:
                word_text = text[i : m.end()]
                try:
                    value: Decimal | str = Decimal(m.group().strip())
                except InvalidOperation:  # pragma: no cover — regex guarantees validity
                    value = m.group().strip()
                tokens.append(Word(c.upper(), value, word_text))
                i = m.end()
                seen_content = True
                continue

            # X#100  X[#1+2]  X-#100
            j = i + 1
            if j < n and text[j] in "+-":
                j += 1
            if j < n and text[j] == "#":
                mv = _MACRO_VAR.match(text, j)
                if mv is not None:
                    j = _match_brackets(text, j + 1) if text[j + 1] == "[" else mv.end()
                    tokens.append(Word(c.upper(), text[i + 1 : j], text[i:j]))
                    i = j
                    seen_content = True
                    continue
            if j < n and text[j] == "[":
                j = _match_brackets(text, j)
                tokens.append(Word(c.upper(), text[i + 1 : j], text[i:j]))
                i = j
                seen_content = True
                continue

            # bare letter (or letters) without a value
            j = i + 1
            while j < n and text[j].isalpha():
                j += 1
            issue("word-no-value", f"address {text[i:j]!r} without a numeric value")
            tokens.append(Text("other", text[i:j]))
            i = j
            seen_content = True
            continue

        # anything else: one character of garbage
        issue("unexpected-char", f"unexpected character {c!r}")
        tokens.append(Text("other", c))
        i += 1
        seen_content = True

    return tuple(tokens), issues


# --------------------------------------------------------------------------- fast path
#
# Almost every line of a real program is nothing but address words, spaces and
# perhaps a comment. For those one C-level ``findall`` splits the line; the
# reference tokeniser above runs only for the rest (macros, ``%``, block skip,
# unclosed comments, stray characters), so both always agree.
#
# Why the regex cannot disagree with ``_tokenize_slow``:
# * a word needs a sign, digit, dot or space right after its letter, while every
#   macro keyword (IF, GOTO, DO, …) has a second letter there, so a keyword can
#   never be read as a word;
# * any character the regex does not cover leaves a gap, and a gap sends the
#   whole line to the reference tokeniser.

_WORD_RE = r"[A-Za-z]\s*[+-]?(?:\d+\.?\d*|\.\d+)"
_INTERN_LIMIT = 1 << 17
_MEMO_LIMIT = 1 << 16

# Interned fast-path tokens, shared by every program and keyed by their text: a
# word like ``G01`` or ``F300.`` is one object however many lines carry it. The
# kind follows from the first character, so one table serves words, spaces and
# comments. Bounded: cleared when full.
_tokens: dict[str, Token] = {}

# Frozen dataclasses pay for ``object.__setattr__`` on every field in ``__init__``;
# the hot path fills the slots through their descriptors instead (same objects).
_word_addr = Word.__dict__["addr"].__set__
_word_value = Word.__dict__["value"].__set__
_word_text = Word.__dict__["text"].__set__
_new = object.__new__


def _make_token(piece: str) -> Token:
    if len(_tokens) >= _INTERN_LIMIT:
        _tokens.clear()
    c = piece[0]
    tok: Token
    if c.isalpha():
        tok = _new(Word)
        _word_addr(tok, c.upper())
        _word_value(tok, Decimal(piece[1:].strip()))
        _word_text(tok, piece)
    elif c in "(;":
        tok = Text("comment", piece)
    else:
        tok = Text("space", piece)
    _tokens[piece] = tok
    return tok


_BLOCK_WORDS: dict[str, Callable[[str], re.Match[str] | None]] = {}


def _block_word(letter: str) -> Callable[[str], re.Match[str] | None]:
    """``search`` for the first word with this address letter, value in group 1."""
    found = re.compile(
        f"[{letter.upper()}{letter.lower()}]" + r"\s*([+-]?(?:\d+\.?\d*|\.\d+))"
    ).search
    _BLOCK_WORDS[letter] = found
    return found


_line_slots = tuple(
    Line.__dict__[name].__set__
    for name in ("index", "tokens", "eol", "kind", "block_number", "skipped", "_words")
)


def _new_line(
    index: int,
    tokens: tuple[Token, ...],
    eol: str,
    kind: LineKind,
    block: int | None,
    skipped: bool,
    words: tuple[Word, ...],
) -> Line:
    """``Line(index, tokens, eol, kind, block, skipped)`` with ``words`` precomputed."""
    line = _new(Line)
    s_index, s_tokens, s_eol, s_kind, s_block, s_skipped, s_words = _line_slots
    s_index(line, index)
    s_tokens(line, tokens)
    s_eol(line, eol)
    s_kind(line, kind)
    s_block(line, block)
    s_skipped(line, skipped)
    s_words(line, words)
    return line


_ZERO_TO_THREE = frozenset(Decimal(n) for n in _MOTION_G)
_Parsed = tuple[
    tuple[Token, ...], LineKind, int | None, bool, tuple[Word, ...], tuple[tuple[str, str], ...]
]


class Dialect:
    """Everything the tokeniser needs from a profile, precomputed once.

    Also the ``LineParser`` that ``Program`` reads its lines through: it memoises
    whole lines by their text, so repeated lines cost one dictionary lookup.
    """

    __slots__ = ("_fast", "_full", "_memo", "axes", "block", "profile")

    def __init__(self, profile: Profile) -> None:
        self.profile = profile
        self.axes = frozenset(profile.axes)
        self.block = profile.block_number
        self._memo: dict[str, _Parsed] = {}
        parts = [_WORD_RE, r"\s+"]
        if profile.paren_comments:
            parts.append(r"\([^)]*\)")
        if profile.semicolon_comments:
            parts.append(r";.*")
        specials = (profile.skip_address, *profile.program_delimiters)
        # a dialect whose skip mark or delimiter could look like a word or a space
        # would need the reference tokeniser's ordering, so it never takes the fast path
        unsafe = any(not c or c.isalnum() or c.isspace() or c in "+-.();" for c in specials)
        self._fast = None if unsafe else re.compile("|".join(parts)).findall
        # the same split as a yes/no test that builds nothing; atomic and possessive,
        # so it commits to each piece exactly as findall does and cannot backtrack
        self._full = None if unsafe else re.compile("(?>" + "|".join(parts) + ")*+").fullmatch

    # -- tokens -------------------------------------------------------------

    def fast_pieces(self, text: str) -> list[str] | None:
        """The fast path's split of ``text`` into token texts, or ``None`` if it
        cannot handle the line. A piece is a word if it starts with a letter, a
        comment if it starts with ``(`` or ``;``, whitespace otherwise."""
        fast = self._fast
        if fast is None:
            return None
        pieces: list[str] = fast(text)
        if sum(map(len, pieces)) != len(text):
            return None
        return pieces

    def outline(self, text: str) -> tuple[bool, int | None, list[tuple[int, int]]] | None:
        """``(blank, block number, comment spans)`` of a line without building tokens,
        or ``None`` if the fast path cannot read it (then parse the line).

        Agrees with ``line()``: ``blank`` is ``kind is LineKind.BLANK``, the block
        number is the first block word's integer value, and the spans are the
        ``(start, end)`` offsets of the comment tokens.
        """
        full = self._full
        if full is None or full(text) is None:
            return None
        block_addr = self.block
        if "(" not in text and ";" not in text:
            # Only words and spaces, and every letter starts a word: the first block
            # letter is the first block word, and a line with no word is blank.
            if not text.strip():
                return True, None, []
            if len(block_addr) != 1 or not block_addr.isalpha():
                return False, None, []
            found = (_BLOCK_WORDS.get(block_addr) or _block_word(block_addr))(text)
            if found is None:
                return False, None, []
            value = Decimal(found.group(1))
            return False, int(value) if value == value.to_integral_value() else None, []
        pieces = self.fast_pieces(text)
        assert pieces is not None
        blank = True
        seen_block = False
        block: int | None = None
        spans: list[tuple[int, int]] = []
        pos = 0
        for piece in pieces:
            end = pos + len(piece)
            c = piece[0]
            if c.isalpha():
                blank = False
                if not seen_block and c.upper() == block_addr:
                    seen_block = True
                    value = Decimal(piece[1:].strip())
                    if value == value.to_integral_value():
                        block = int(value)
            elif c in "(;":
                blank = False
                spans.append((pos, end))
            pos = end
        return blank, block, spans

    def fast_tokens(self, text: str) -> tuple[Token, ...] | None:
        """Tokens of a plain line, or ``None`` when the reference tokeniser is needed."""
        fast = self._fast
        if fast is None:
            return None
        pieces: list[str] = fast(text)
        if sum(map(len, pieces)) != len(text):
            return None  # something the fast path does not handle
        get = _tokens.get
        return tuple([get(piece) or _make_token(piece) for piece in pieces])

    def tokenize(self, text: str, line_no: int = 0) -> tuple[tuple[Token, ...], list[ParseIssue]]:
        tokens = self.fast_tokens(text)
        if tokens is not None:
            return tokens, []
        return _tokenize_slow(text, self.profile, line_no)

    # -- whole lines --------------------------------------------------------

    def _parse(self, raw: str) -> _Parsed:
        tokens = self.fast_tokens(raw)
        problems: tuple[tuple[str, str], ...] = ()
        if tokens is None:
            tokens, issues = _tokenize_slow(raw, self.profile, 0)
            problems = tuple((i.code, i.message) for i in issues)
        kind, block, skipped, words = self._describe(tokens)
        return tokens, kind, block, skipped, words, problems

    def _lookup(self, raw: str) -> _Parsed:
        memo = self._memo
        parsed = memo.get(raw)
        if parsed is None:
            if len(memo) >= _MEMO_LIMIT:
                memo.clear()
            parsed = memo[raw] = self._parse(raw)
        return parsed

    def line(self, raw: str, eol: str, index: int) -> Line:
        tokens, kind, block, skipped, words, _ = self._lookup(raw)
        return _new_line(index, tokens, eol, kind, block, skipped, words)

    def issues(self, raw: str, index: int) -> list[ParseIssue]:
        full = self._full
        if full is not None and full(raw) is not None:
            return []  # plain lines have nothing to report; skip building tokens
        return [ParseIssue(index, code, msg) for code, msg in self._lookup(raw)[5]]

    # -- classification -----------------------------------------------------

    def describe(self, tokens: tuple[Token, ...]) -> tuple[LineKind, int | None, bool]:
        """``(kind, block number, skipped)`` of a tokenised line."""
        return self._describe(tokens)[:3]  # type: ignore[return-value]

    def _describe(
        self, tokens: tuple[Token, ...]
    ) -> tuple[LineKind, int | None, bool, tuple[Word, ...]]:
        """``(kind, block number, skipped, words)`` of a tokenised line, in one pass."""
        block_addr = self.block
        axes = self.axes
        has_word = has_axis = has_g = has_m = has_comment = False
        has_percent = has_other = skipped = False
        non_block = False
        only_o = True
        block: int | None = None
        seen_block = False
        words: list[Word] = []
        for t in tokens:
            if t.__class__ is Word:
                has_word = True
                a = t.addr  # type: ignore[union-attr]
                if a != "N":  # Line.words leaves out N, whatever the profile calls blocks
                    words.append(t)  # type: ignore[arg-type]
                if a == block_addr:
                    if not seen_block:
                        seen_block = True
                        v = t.value  # type: ignore[union-attr]
                        if isinstance(v, Decimal) and v == v.to_integral_value():
                            block = int(v)
                    continue
                non_block = True
                if a != "O":
                    only_o = False
                if a in axes:
                    has_axis = True
                elif a == "G":
                    has_g = True
                    if t.value in _ZERO_TO_THREE:  # type: ignore[union-attr]
                        has_axis = True  # G00–G03 count as motion even without axes
                elif a == "M":
                    has_m = True
                continue
            k = t.kind  # type: ignore[union-attr]  # ty: ignore[unresolved-attribute]
            if k == "space":
                continue
            if k == "comment":
                has_comment = True
            elif k == "skip":
                skipped = True
            elif k == "percent":
                has_percent = True
            else:
                has_other = True

        if not has_word and not (has_comment or skipped or has_percent or has_other):
            kind = LineKind.BLANK
        elif has_percent:
            kind = LineKind.HEADER
        elif not non_block:
            kind = LineKind.COMMENT if has_comment and not has_other else LineKind.OTHER
        elif only_o:
            kind = LineKind.HEADER
        elif has_axis:
            kind = LineKind.MOTION
        elif has_g:
            kind = LineKind.PREP
        elif has_m:
            kind = LineKind.MCODE
        else:
            kind = LineKind.OTHER
        return kind, block, skipped, tuple(words)


_dialects: dict[int, tuple[Profile, Dialect]] = {}


def dialect(profile: Profile) -> Dialect:
    """The (cached) dialect of a profile."""
    entry = _dialects.get(id(profile))
    if entry is None or entry[0] is not profile:
        entry = _dialects[id(profile)] = (profile, Dialect(profile))
    return entry[1]


# --------------------------------------------------------------------------- public API


def tokenize(
    text: str, profile: Profile, line_no: int = 0
) -> tuple[tuple[Token, ...], list[ParseIssue]]:
    """Tokenise one line (without terminator)."""
    return dialect(profile).tokenize(text, line_no)


def parse_line(
    content: str, eol: str, index: int, profile: Profile
) -> tuple[Line, list[ParseIssue]]:
    d = dialect(profile)
    return d.line(content, eol, index), d.issues(content, index)


def parse_text(text: str, profile: Profile) -> Program:
    """Split a whole program into lines. ``parse_text(t).text == t`` for any ``t``.

    Nothing is tokenised here: lines are parsed when they are read.
    """
    raw, eol = split_raw(text)
    return Program(raw, eol, dialect(profile))
