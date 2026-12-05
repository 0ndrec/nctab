"""The machinery that keeps huge programs fast must agree with the simple paths.

Every shortcut here (regex tokeniser, line outline, lazy program, state
snapshots, anchored diff, editor documents) has a slow, obvious counterpart; these
tests pin the two together.
"""

from __future__ import annotations

import difflib
import random
import shutil
from decimal import Decimal
from itertools import product
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from textual.document._document import Document

from nctab.app import NctabApp
from nctab.core.model import Line
from nctab.core.parse import _tokenize_slow, dialect, parse_text, split_lines, split_raw
from nctab.core.state import StateIndex, apply_line, initial_state
from nctab.diff import seq
from nctab.diff.normalize import (
    DiffOptions,
    _normalize_pieces,
    _normalize_tokens,
    normalize,
    normalize_line,
)
from nctab.ops.renumber import RenumberSpec, renumber
from nctab.profiles.loader import Profile, load_profile
from nctab.tui.document import NcDocument, NcWrappedDocument
from tests.conftest import GOLDEN_DIR

# Lines built from the pieces NC programs are made of, so most take the fast path
# and some (macros, %, block skip, stray characters) fall back to the reference.
_PIECES = st.sampled_from(
    [
        "N10", "n20", "G01", "g1", "X12.5", "x-.5", "Y+3.", "Z 1.0", "F300.", "T3", "M06",
        "N1.5", " ", "  ", "\t", "(cut)", "(N5 X1)", "; note", "#100", "[#1+2]", "/", "%",
        "IF", "GOTO10", "?", "(", "X", "1",
    ]
)  # fmt: skip
_LINES = st.lists(_PIECES, max_size=8).map("".join)


@pytest.fixture(scope="module", params=["fanuc-mill", "siemens-iso"])
def profile(request: pytest.FixtureRequest) -> Profile:
    return load_profile(request.param)


# --------------------------------------------------------------------------- tokeniser


@settings(max_examples=300)
@given(_LINES)
def test_fast_tokens_agree_with_reference(text: str) -> None:
    for name in ("fanuc-mill", "siemens-iso"):
        profile = load_profile(name)
        fast = dialect(profile).fast_tokens(text)
        if fast is None:
            continue
        slow, issues = _tokenize_slow(text, profile)
        assert fast == slow
        assert not issues


@settings(max_examples=300)
@given(_LINES)
def test_parsed_line_equals_plain_construction(text: str) -> None:
    profile = load_profile("fanuc-mill")
    d = dialect(profile)
    line = d.line(text, "\n", 7)
    tokens, _ = _tokenize_slow(text, profile)
    kind, block, skipped = d.describe(tokens)
    assert line == Line(7, tokens, "\n", kind, block, skipped)
    assert line.words == tuple(t for t in tokens if hasattr(t, "addr") and t.addr != "N")


@settings(max_examples=300)
@given(_LINES)
def test_outline_agrees_with_parse(text: str) -> None:
    d = dialect(load_profile("fanuc-mill"))
    facts = d.outline(text)
    if facts is None:
        return
    blank, block, spans = facts
    line = d.line(text, "", 0)
    assert blank == (line.kind.value == "blank")
    assert block == line.block_number
    pos, expected = 0, []
    for t in line.tokens:
        if getattr(t, "kind", None) == "comment":
            expected.append((pos, pos + len(t.text)))
        pos += len(t.text)
    assert spans == expected


@pytest.mark.parametrize(
    "text",
    ["", "a", "a\n", "\n", "a\nb", "a\r\nb\r\n", "a\rb", "a\nb\r\nc", "x\n\n\ny", "\r\n\r\n"],
)
def test_split_raw_matches_split_lines(text: str) -> None:
    raw, eol = split_raw(text)
    assert list(zip(raw, eol, strict=True)) == split_lines(text)
    assert "".join(r + e for r, e in zip(raw, eol, strict=True)) == text


# --------------------------------------------------------------------------- lazy program


def test_program_lines_are_parsed_on_demand(fanuc: Profile) -> None:
    text = "%\nO1000\nN10 G90 G54\nN20 X1. Y2.\nN20 X1. Y2.\n%\n"
    program = parse_text(text, fanuc)
    assert program.text == text
    assert len(program) == 6
    assert program[-1].raw == "%"
    assert program.lines[1:3] == [program[1], program[2]]
    assert program[3] == program[4].with_tokens(program[4].tokens, index=3)
    with pytest.raises(IndexError):
        program[6]

    changed = program.with_raw_changes({3: "N20 X5."})
    assert changed[3].raw == "N20 X5." and changed[3].eol == "\n"
    assert program[3].raw == "N20 X1. Y2."  # the original is untouched
    assert changed.raw_lines[4] is program.raw_lines[4]  # untouched text is shared
    assert program.with_changes({}) is program


# --------------------------------------------------------------------------- state index


def test_state_index_matches_a_walk_from_the_top(fanuc: Profile) -> None:
    rnd = random.Random(3)
    choices = ["G90", "G91", "G00 X1.", "G01 Z-1. F100.", "T2 M06", "G41 D2", "G40", "X5.", ""]
    lines = [rnd.choice(choices) for _ in range(900)]
    program = parse_text("\n".join(lines), fanuc)
    index = StateIndex(fanuc, stride=16)

    def walk(row: int):
        state = initial_state(fanuc)
        for i in range(row + 1):
            state = apply_line(state, program[i], fanuc)
        return state

    for row in (0, 15, 16, 17, 400, 899, 33, 5):
        assert index.state_at(row, program.__getitem__) == walk(row)

    lines[100] = "G91"  # an edit invalidates from its row down
    program = parse_text("\n".join(lines), fanuc)
    index.invalidate(100)
    for row in (99, 100, 101, 899):
        assert index.state_at(row, program.__getitem__) == walk(row)


# --------------------------------------------------------------------------- diff


def _apply(a: list[str], b: list[str], codes: list[seq.Opcode]) -> list[str]:
    out: list[str] = []
    i = j = 0
    for tag, i1, i2, j1, j2 in codes:
        assert (i1, j1) == (i, j)  # contiguous
        if tag == "equal":
            assert a[i1:i2] == b[j1:j2]
            out += a[i1:i2]
        else:
            assert tag in ("replace", "delete", "insert")
            out += b[j1:j2]
        i, j = i2, j2
    assert (i, j) == (len(a), len(b))
    return out


def test_large_diff_path_is_a_valid_edit_script(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seq, "SMALL", 40)  # take the anchored path on small inputs
    rnd = random.Random(7)
    for _ in range(600):
        alphabet = rnd.randint(1, 25)
        a = [str(rnd.randrange(alphabet)) for _ in range(rnd.randint(0, 90))]
        b = list(a)
        for _ in range(rnd.randint(0, 12)):
            k = rnd.randrange(3)
            if k == 0 and b:
                del b[rnd.randrange(len(b))]
            elif k == 1:
                b.insert(rnd.randint(0, len(b)), str(rnd.randrange(alphabet + 4)))
            elif b:
                b[rnd.randrange(len(b))] = str(rnd.randrange(alphabet + 4))
        assert _apply(a, b, seq.opcodes(a, b)) == b


def test_large_diff_finds_the_small_change() -> None:
    a = [f"N{i} X{i}." for i in range(5000)]
    b = list(a)
    b[2500] = "N2500 X0."
    del b[100]
    codes = [c for c in seq.opcodes(a, b) if c[0] != "equal"]
    assert codes == [("delete", 100, 101, 100, 100), ("replace", 2500, 2501, 2499, 2500)]


def test_unified_diff_matches_difflib_on_small_inputs() -> None:
    rnd = random.Random(11)
    for _ in range(200):
        a = [f"{rnd.randrange(6)}\n" for _ in range(rnd.randint(0, 30))]
        b = [f"{rnd.randrange(6)}\n" for _ in range(rnd.randint(0, 30))]
        for n in (0, 1, 3):
            assert list(seq.unified_diff(a, b, "x", "y", n)) == list(
                difflib.unified_diff(a, b, "x", "y", n=n)
            )


@pytest.mark.parametrize("flags", list(product([False, True], repeat=4)))
def test_piece_normalisation_equals_token_normalisation(flags: tuple[bool, ...]) -> None:
    profile = load_profile("fanuc-mill")
    d = dialect(profile)
    opts = DiffOptions(*flags[:3], False, flags[3])  # numbers by value needs the tokens
    for text in ["N10 G01 X1.  Y2. (cut)", "n20x1;c", "  ", "", "N5 (N6) X 1", "G1 X1 "]:
        pieces = d.fast_pieces(text)
        assert pieces is not None
        tokens, _ = d.tokenize(text)
        assert _normalize_pieces(pieces, "N", opts) == _normalize_tokens(tokens, "N", opts)
    program = parse_text("N10 X1.\nN20 #1=2\nN30 X1.\n(N5) X1\n", profile)
    for numeric in (False, True):
        full = DiffOptions(*flags[:3], numeric, flags[3])
        assert normalize(program, profile, full) == [
            normalize_line(line, profile, full) for line in program.lines
        ]


# --------------------------------------------------------------------------- renumber


def test_renumber_warns_past_the_controls_limit(fanuc: Profile) -> None:
    program = parse_text("G90\nX1.\nX2.\n", fanuc)
    result = renumber(program, RenumberSpec(start=99990, step=10), fanuc)
    assert [line.block_number for line in result.program.lines] == [99990, 100000, 100010]
    assert any("N99999 from line 2" in w for w in result.warnings)
    assert not renumber(program, RenumberSpec(start=10), fanuc).warnings
    generic = load_profile("generic-iso")
    assert generic.max_block_number is None
    assert not renumber(program, RenumberSpec(start=99990), generic).warnings


# --------------------------------------------------------------------------- editor documents


def test_nc_document_tracks_text_size_and_edits() -> None:
    text = "N10 G01 X1.\nN20 X22222.5 Y3.\n\tN30\n"
    doc, ref = NcDocument(text), Document(text)
    assert doc.text == text
    rnd = random.Random(5)
    for _ in range(300):
        rows = ref.line_count
        r1 = rnd.randrange(rows)
        r2 = rnd.randrange(r1, rows)
        c1 = rnd.randint(0, len(ref[r1]))
        c2 = rnd.randint(0, len(ref[r2])) if r2 > r1 else rnd.randint(c1, len(ref[r2]))
        insert = rnd.choice(["", "x", "XXXXXXXXXXXXXXXXXXXXXXXX", "\n", "a\nb", "\t"])
        assert doc.replace_range((r1, c1), (r2, c2), insert) == ref.replace_range(
            (r1, c1), (r2, c2), insert
        )
        assert doc.lines == ref.lines
        assert doc.text == ref.text
        assert doc.get_size(4) == ref.get_size(4)
    assert doc.version == 300
    assert doc.take_edited_from() is not None
    assert doc.take_edited_from() is None


def test_nc_document_program_matches_parse_text(fanuc: Profile) -> None:
    for text in ["", "a", "a\n", "\n", "N10 X1.\nN20 X2.", "N10\r\nN20\r\n"]:
        doc = NcDocument(text)
        program = doc.program(dialect(fanuc))
        expected = parse_text(doc.text, fanuc)
        assert list(program.raw_lines) == list(expected.raw_lines)
        assert list(program.eols) == list(expected.eols)


def test_unwrapped_document_views_follow_edits() -> None:
    doc = NcDocument("a\nbb\n\tccc")
    wrapped = NcWrappedDocument(doc, tab_width=4)
    assert wrapped.height == 3
    assert wrapped._offset_to_line_info[2] == (2, 0)
    assert wrapped._offset_to_line_info[-1] == (2, 0)
    assert wrapped.get_offsets(1) == []
    assert wrapped.get_tab_widths(2) == [4, 0]
    doc.replace_range((0, 0), (0, 0), "x\ny\n")
    assert wrapped.height == 5  # no wrap_range needed: the views read the document
    assert wrapped.location_to_offset((4, 1)).y == 4
    assert wrapped.offset_to_location(wrapped.location_to_offset((3, 1))) == (3, 1)
    with pytest.raises(IndexError):
        wrapped._offset_to_line_info[5]
    wrapped.wrap(2)  # soft wrap on: the stock tables come back
    assert wrapped.height == sum(len(wrapped.get_offsets(i)) + 1 for i in range(doc.line_count))


def test_decimal_block_numbers_are_not_integers() -> None:
    d = dialect(load_profile("fanuc-mill"))
    assert d.outline("N1.5 X1") == (False, None, [])
    assert d.line("N1.5 X1", "", 0).block_number is None
    assert d.line("N2. X1", "", 0).block_number == 2
    assert d.outline("N2. X1") == (False, 2, [])
    assert Decimal("2.") == 2


async def test_editor_program_state_and_minimal_apply(tmp_path: Path) -> None:
    work = tmp_path / "pocket.nc"
    shutil.copy(GOLDEN_DIR / "pocket.nc", work)
    profile = load_profile("fanuc-mill")
    app = NctabApp(path=work, profile=profile)
    async with app.run_test() as pilot:
        editor = app.editor
        assert isinstance(editor.document, NcDocument)
        assert isinstance(editor.wrapped_document, NcWrappedDocument)
        editor.goto_line(6)
        await pilot.press("x", "1")
        await pilot.pause()
        program = editor.program
        assert program.text == editor.text
        assert list(program.raw_lines) == list(parse_text(editor.text, profile).raw_lines)
        assert program is editor.program  # cached until the text changes
        for row in range(len(program)):
            state = initial_state(profile)
            for i in range(row + 1):
                state = apply_line(state, program[i], profile)
            assert editor.state_at(row) == state
        assert app.modified

        before = editor.text
        newline = editor.document.newline
        lines = before.split(newline)
        lines[3] = lines[3] + " (edited)"
        assert editor.apply_text(newline.join(lines))
        assert editor.text == newline.join(lines)
        assert not editor.apply_text(editor.text)
        editor.undo()
        assert editor.text == before
        await pilot.press("backspace", "backspace")
        await pilot.pause()
        assert not app.modified  # back to the saved text
