"""Editor documents whose per-keystroke cost does not grow with the program.

Textual's ``Document`` and ``WrappedDocument`` are written for source files of a
few thousand lines. Several of their bookkeeping steps walk the whole document
on every edit or even on every rendered row:

* ``TextArea.render_line`` asks for ``self.text`` (a join of every line) to decide
  whether to draw the placeholder;
* ``TextArea._refresh_size`` calls ``Document.get_size``, which measures the cell
  width of every line;
* ``WrappedDocument.height`` sums over every line, and ``wrap`` / ``wrap_range``
  rebuild or shift per-line tables of the whole document.

On a million-line program each of those is a visible pause. ``NcDocument`` caches
the text and the widest line and keeps them current from ``replace_range`` (the
one place a document changes). ``NcWrappedDocument``, while soft wrap is off (the
editor's default), keeps no per-line tables at all: without wrapping every line is
one row, so the tables are computed views of the document. With soft wrap on it is
the stock ``WrappedDocument``, apart from an O(1) ``height``.
"""

from __future__ import annotations

from textual._cells import cell_len
from textual.document._document import Document, EditResult, Location
from textual.document._wrapped_document import WrappedDocument
from textual.expand_tabs import get_tab_widths
from textual.geometry import Size

from nctab.core.model import Program
from nctab.core.parse import Dialect


def _width(line: str, tab_width: int) -> int:
    if "\t" in line:
        line = line.expandtabs(tab_width)
    return len(line) if line.isascii() else cell_len(line)


class NcDocument(Document):
    """A ``Document`` that tracks its version, text and width as it is edited."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.version = 0
        """Bumped by every edit."""
        self._text: str | None = (
            text if text and text.count(self._newline) == len(self._lines) - 1 else None
        )
        self._width: dict[int, int] = {}  # tab width -> widest line, while known
        self._edited_from: int | None = None

    # -- edits ----------------------------------------------------------------

    def replace_range(self, start: Location, end: Location, text: str) -> EditResult:
        top_row = min(start, end)[0]
        bottom_row = max(start, end)[0]
        lines = self._lines
        if self._width:
            removed = lines[top_row : bottom_row + 1]
            for tab_width, widest in list(self._width.items()):
                if any(_width(line, tab_width) >= widest for line in removed):
                    del self._width[tab_width]  # the widest line may be gone: measure again
        result = super().replace_range(start, end, text)
        self.version += 1
        self._text = None
        new_bottom = result.end_location[0]
        if self._width:
            added = lines[top_row : new_bottom + 1]
            for tab_width, widest in self._width.items():
                self._width[tab_width] = max(widest, *(_width(line, tab_width) for line in added))
        if self._edited_from is None or top_row < self._edited_from:
            self._edited_from = top_row
        return result

    def take_edited_from(self) -> int | None:
        """The first row changed since the last call (``None`` if nothing changed)."""
        row, self._edited_from = self._edited_from, None
        return row

    # -- cached views ---------------------------------------------------------

    @property
    def text(self) -> str:
        text = self._text
        if text is None:
            text = self._text = self._newline.join(self._lines)
        return text

    @property
    def is_empty(self) -> bool:
        """``not document.text``, without building the text."""
        lines = self._lines
        return len(lines) == 1 and not lines[0]

    def get_size(self, tab_width: int) -> Size:
        widest = self._width.get(tab_width)
        if widest is None:
            widest = self._width[tab_width] = max(
                (_width(line, tab_width) for line in self._lines), default=0
            )
        return Size(widest, len(self._lines))

    def program(self, dialect: Dialect) -> Program:
        """The document as a program, line for line (the text is not copied).

        Row ``i`` of the document is line ``i`` of the program, except that the
        empty row after a final newline is that newline, as in ``parse_text``.
        """
        lines = self._lines
        newline = str(self._newline)
        if len(lines) > 1 and not lines[-1]:
            raw = lines[:-1]
            eol: list[str] = [newline] * len(raw)
        else:
            raw = list(lines)
            eol = [newline] * (len(raw) - 1)
            eol.append("")
        return Program(raw, eol, dialect)


class _Rows:
    """``_offset_to_line_info`` without wrapping: row ``y`` is line ``y``, section 0.

    These views stand in for ``WrappedDocument``'s per-line lists. Textual only
    takes their length and indexes them by row or line (slices are used by
    ``wrap_range``, which never runs on them), so that is all they offer.
    """

    __slots__ = ("_lines",)

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def __len__(self) -> int:
        return len(self._lines)

    def _row(self, y: int) -> int:
        n = len(self._lines)
        if y < 0:
            y += n
        if not 0 <= y < n:
            raise IndexError("row out of range")
        return y

    def __getitem__(self, y: int) -> tuple[int, int]:
        return (self._row(y), 0)


class _LineOffsets(_Rows):
    """``_line_index_to_offsets`` without wrapping: line ``i`` is row ``i``."""

    __slots__ = ()

    def __getitem__(self, y: int) -> list[int]:  # ty: ignore[invalid-method-override]
        return [self._row(y)]


class _WrapOffsets(_Rows):
    """``_wrap_offsets`` without wrapping: no line is split."""

    __slots__ = ()

    def __getitem__(self, y: int) -> list[int]:  # ty: ignore[invalid-method-override]
        self._row(y)
        return []


class _TabWidths(_Rows):
    """``_tab_width_cache``, measured when a line is drawn rather than on every edit."""

    __slots__ = ("_tab_width",)

    def __init__(self, lines: list[str], tab_width: int) -> None:
        super().__init__(lines)
        self._tab_width = tab_width

    def __getitem__(self, y: int) -> list[int]:  # ty: ignore[invalid-method-override]
        line = self._lines[self._row(y)]
        if "	" not in line:
            return [0]
        return [width for _, width in get_tab_widths(line, self._tab_width)]


class NcWrappedDocument(WrappedDocument):
    """``WrappedDocument`` that does no per-line work while soft wrap is off."""

    def wrap(self, width: int, tab_width: int | None = None) -> None:
        if width:
            super().wrap(width, tab_width)
            return
        self._width = 0
        if tab_width:
            self._tab_width = tab_width
        lines = self.document.lines  # the live list: the views follow every edit
        self._wrap_offsets = _WrapOffsets(lines)  # ty: ignore[invalid-assignment]
        self._offset_to_line_info = _Rows(lines)  # ty: ignore[invalid-assignment]
        self._line_index_to_offsets = _LineOffsets(lines)  # ty: ignore[invalid-assignment]
        self._tab_width_cache = _TabWidths(lines, self._tab_width)  # ty: ignore[invalid-assignment]

    def wrap_range(self, start: Location, old_end: Location, new_end: Location) -> None:
        if self._width or not isinstance(self._wrap_offsets, _WrapOffsets):
            super().wrap_range(start, old_end, new_end)
        # unwrapped: the views already reflect the edited document

    @property
    def height(self) -> int:
        return len(self._offset_to_line_info)  # one entry per visual row
