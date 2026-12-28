"""Go to, renumber and transform dialogs. Find and replace live in test_search_dialog.py."""

from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from textual import work
from textual.app import App, ComposeResult
from textual.widgets import Button, Checkbox, Input, Select, Static

from nctab.app import NctabApp
from nctab.config import Config, DefaultsConfig, Settings
from nctab.ops.renumber import RenumberSpec
from nctab.tui.dialogs import (
    GotoDialog,
    RenumberDialog,
    SaveAsDialog,
    TransformDialog,
    TransformRequest,
)
from tests.conftest import GOLDEN_DIR

POCKET = GOLDEN_DIR / "pocket.nc"


@pytest.fixture
def program_file(tmp_path: Path) -> Path:
    dst = tmp_path / "pocket.nc"
    shutil.copy(POCKET, dst)
    return dst


class Host(App[None]):
    """Minimal host so a dialog can be pushed without the whole editor.

    ``push_screen_wait`` has to run inside a worker, which is also how the real
    app drives its dialogs.
    """

    def __init__(self, screen) -> None:
        super().__init__()
        self.dialog = screen
        self.result: object = "unset"

    def compose(self) -> ComposeResult:
        return []

    def on_mount(self) -> None:
        self.show_dialog()

    @work
    async def show_dialog(self) -> None:
        self.result = await self.push_screen_wait(self.dialog)


async def press_button(app, pilot, selector: str) -> None:
    """Press a dialog button by id.

    ``pilot.click`` needs the target to be inside the visible region, which makes
    the test depend on the terminal size; pressing the widget does not.
    """
    screen = app.dialog if isinstance(app, Host) else app.screen
    screen.query_one(selector, Button).press()
    await pilot.pause()
    await pilot.pause()


async def ready(app: Host, pilot) -> None:
    """Wait until the worker has pushed the dialog and its widgets exist."""
    for _ in range(40):
        await pilot.pause()
        if app.dialog.is_mounted and app.dialog.children:
            await pilot.pause()
            return
    raise AssertionError("dialog never mounted")


# --------------------------------------------------------------------------- goto


async def test_goto_dialog_returns_the_text() -> None:
    app = Host(GotoDialog())
    async with app.run_test() as pilot:
        await ready(app, pilot)
        app.dialog.query_one("#goto-target", Input).value = "N120"
        await pilot.press("enter")
        await pilot.pause()
    assert app.result == "N120"


async def test_goto_dialog_escape_cancels() -> None:
    app = Host(GotoDialog())
    async with app.run_test() as pilot:
        await ready(app, pilot)
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is None


# --------------------------------------------------------------------------- renumber


async def test_renumber_dialog() -> None:
    app = Host(RenumberDialog())
    async with app.run_test() as pilot:
        await ready(app, pilot)
        app.dialog.query_one("#ren-start", Input).value = "100"
        app.dialog.query_one("#ren-step", Input).value = "5"
        app.dialog.query_one("#ren-width", Input).value = "4"
        app.dialog.query_one("#ren-comments", Checkbox).value = True
        await press_button(app, pilot, "#ren-ok")
        await pilot.pause()
    assert isinstance(app.result, RenumberSpec)
    assert (app.result.start, app.result.step, app.result.width) == (100, 5, 4)
    assert app.result.number_comments is True


async def test_renumber_dialog_rejects_zero_step() -> None:
    app = Host(RenumberDialog())
    async with app.run_test() as pilot:
        await ready(app, pilot)
        app.dialog.query_one("#ren-step", Input).value = "0"
        await press_button(app, pilot, "#ren-ok")
        await pilot.pause()
        assert app.result == "unset"  # still open
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is None


async def test_renumber_dialog_bad_input_falls_back() -> None:
    app = Host(RenumberDialog())
    async with app.run_test() as pilot:
        await ready(app, pilot)
        app.dialog.query_one("#ren-start", Input).value = "abc"
        await press_button(app, pilot, "#ren-ok")
        await pilot.pause()
    assert isinstance(app.result, RenumberSpec)
    assert app.result.start == 10  # the default, not a crash


# --------------------------------------------------------------------------- transform


async def test_transform_dialog_shift() -> None:
    app = Host(TransformDialog(["X", "Y", "Z"]))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        app.dialog.query_one("#tr-z", Input).value = "-0.02"
        await press_button(app, pilot, "#tr-ok")
        await pilot.pause()
    assert isinstance(app.result, TransformRequest)
    assert app.result.kind == "shift"
    assert app.result.values == {"Z": Decimal("-0.02")}


async def test_transform_dialog_shift_needs_an_offset() -> None:
    app = Host(TransformDialog(["X", "Y", "Z"]))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        await press_button(app, pilot, "#tr-ok")
        await pilot.pause()
        assert app.result == "unset"
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is None


async def test_transform_dialog_rotate_needs_an_angle() -> None:
    app = Host(TransformDialog(["X", "Y", "Z"]))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        app.dialog.query_one("#tr-kind", Select).value = "rotate"
        await pilot.pause()
        await press_button(app, pilot, "#tr-ok")
        await pilot.pause()
        assert app.result == "unset"
        app.dialog.query_one("#tr-amount", Input).value = "90"
        await press_button(app, pilot, "#tr-ok")
        await pilot.pause()
    assert isinstance(app.result, TransformRequest)
    assert app.result.kind == "rotate"
    assert app.result.values["amount"] == Decimal(90)


async def test_transform_dialog_mirror_axis() -> None:
    app = Host(TransformDialog(["X", "Y", "Z"]))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        app.dialog.query_one("#tr-kind", Select).value = "mirror"
        await pilot.pause()
        app.dialog.query_one("#tr-axis", Select).value = "Y"
        await press_button(app, pilot, "#tr-ok")
        await pilot.pause()
    assert isinstance(app.result, TransformRequest)
    assert app.result.kind == "mirror" and app.result.axis == "Y"


# --------------------------------------------------------------------------- save as


async def submit_path(app: Host, pilot, text: str | None = None) -> None:
    field = app.dialog.query_one("#saveas-path", Input)
    if text is not None:
        field.value = text
    await pilot.pause()
    field.focus()
    await pilot.press("enter")
    await pilot.pause()


def hint(app: Host) -> str:
    return str(app.dialog.query_one("#saveas-hint", Static).content)


async def test_save_as_starts_with_the_name_selected(program_file: Path) -> None:
    app = Host(SaveAsDialog(program_file.parent, program_file))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        field = app.dialog.query_one("#saveas-path", Input)
        assert field.value == str(program_file)
        assert field.selected_text == "pocket.nc"
        await pilot.press(*"op20.nc")  # typing replaces the name, keeps the folder
        assert field.value == str(program_file.parent / "op20.nc")


async def test_save_as_new_buffer_starts_in_the_folder(tmp_path: Path) -> None:
    app = Host(SaveAsDialog(tmp_path))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        await pilot.press(*"new.nc")
        await submit_path(app, pilot)
    assert app.result == tmp_path / "new.nc"


async def test_save_as_relative_name_is_taken_from_the_folder(program_file: Path) -> None:
    app = Host(SaveAsDialog(program_file.parent, program_file))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        await submit_path(app, pilot, "copy.nc")
    assert app.result == program_file.parent / "copy.nc"


async def test_save_as_same_file_needs_no_confirmation(program_file: Path) -> None:
    app = Host(SaveAsDialog(program_file.parent, program_file))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        await submit_path(app, pilot)
    assert app.result == program_file


async def test_save_as_replacing_another_file_asks_twice(program_file: Path) -> None:
    other = program_file.parent / "other.nc"
    other.write_text("%\n%\n", encoding="utf-8")
    app = Host(SaveAsDialog(program_file.parent, program_file))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        await submit_path(app, pilot, str(other))
        assert app.result == "unset"
        assert "already exists" in hint(app)
        await submit_path(app, pilot)
    assert app.result == other


async def test_save_as_editing_the_name_drops_the_confirmation(program_file: Path) -> None:
    other = program_file.parent / "other.nc"
    other.write_text("%\n%\n", encoding="utf-8")
    third = program_file.parent / "third.nc"
    third.write_text("%\n%\n", encoding="utf-8")
    app = Host(SaveAsDialog(program_file.parent, program_file))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        await submit_path(app, pilot, str(other))
        assert "already exists" in hint(app)
        await submit_path(app, pilot, str(third))  # a different file: ask again
        assert app.result == "unset"
        assert "third.nc already exists" in hint(app)
        await submit_path(app, pilot, str(other))
        assert app.result == "unset"


@pytest.mark.parametrize(
    ("typed", "message"),
    [("   ", "Give a file name"), (".", "is a folder"), ("missing/part.nc", "No folder")],
)
async def test_save_as_refuses_names_it_cannot_write(
    program_file: Path, typed: str, message: str
) -> None:
    app = Host(SaveAsDialog(program_file.parent, program_file))
    async with app.run_test() as pilot:
        await ready(app, pilot)
        await submit_path(app, pilot, typed)
        assert app.result == "unset"
        assert message in hint(app)
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is None


# --------------------------------------------------------------------------- end to end


async def test_goto_through_the_app(program_file: Path) -> None:
    app = NctabApp(path=program_file)
    async with app.run_test() as pilot:
        app.action_goto()
        await pilot.pause()
        app.screen.query_one("#goto-target", Input).value = "N120"
        await pilot.press("enter")
        await pilot.pause()
        line = app.editor.program.lines[app.editor.cursor_location[0]]
        assert line.block_number == 120
        assert "N120" in app.status.message


async def test_goto_rejects_nonsense(program_file: Path) -> None:
    app = NctabApp(path=program_file)
    async with app.run_test() as pilot:
        app.action_goto()
        await pilot.pause()
        app.screen.query_one("#goto-target", Input).value = "banana"
        await pilot.press("enter")
        await pilot.pause()
        assert "cannot parse" in app.status.message


async def test_transform_through_the_dialog(program_file: Path) -> None:
    app = NctabApp(path=program_file)
    async with app.run_test() as pilot:
        app.action_transform()
        await pilot.pause()
        app.screen.query_one("#tr-z", Input).value = "-0.02"
        await press_button(app, pilot, "#tr-ok")
        await pilot.pause()
        assert "Z-3.02 F300" in app.editor.text


async def test_renumber_through_the_dialog(program_file: Path) -> None:
    app = NctabApp(path=program_file)
    async with app.run_test() as pilot:
        app.action_renumber()
        await pilot.pause()
        app.screen.query_one("#ren-start", Input).value = "1000"
        app.screen.query_one("#ren-step", Input).value = "1"
        await press_button(app, pilot, "#ren-ok")
        await pilot.pause()
        assert "N1000 G21" in app.editor.text


async def test_save_as_through_the_app(program_file: Path) -> None:
    original = program_file.read_bytes()
    app = NctabApp(path=program_file)
    async with app.run_test() as pilot:
        app.editor.insert("(OP20)\n", (1, 0))
        app.mark_modified()
        await pilot.press("f12")
        await pilot.pause()
        assert isinstance(app.screen, SaveAsDialog)
        await pilot.press(*"op20.nc", "enter")
        await pilot.pause()
        target = program_file.parent / "op20.nc"
        assert app.path == target
        assert app.modified is False
        assert "op20.nc" in app.sub_title
        assert "(OP20)" in target.read_text(encoding="utf-8")
    assert program_file.read_bytes() == original  # the old file is left alone


async def test_save_as_escape_writes_nothing(program_file: Path) -> None:
    app = NctabApp(path=program_file)
    async with app.run_test() as pilot:
        app.editor.insert("(edit)\n", (0, 0))
        app.mark_modified()
        app.action_save_as()
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert app.path == program_file
        assert app.modified is True
    assert sorted(p.name for p in program_file.parent.iterdir()) == ["pocket.nc"]


async def test_save_on_a_new_buffer_asks_for_a_name(tmp_path: Path) -> None:
    config = Config(settings=Settings(defaults=DefaultsConfig(directory=str(tmp_path))))
    app = NctabApp(config=config)
    async with app.run_test() as pilot:
        app.editor.insert("%\nN10 M30\n%\n", (0, 0))
        app.mark_modified()
        app.action_save()
        await pilot.pause()
        assert isinstance(app.screen, SaveAsDialog)
        await pilot.press(*"new.nc", "enter")
        await pilot.pause()
        assert app.path == tmp_path / "new.nc"
        assert app.modified is False
    assert (tmp_path / "new.nc").read_text(encoding="utf-8") == "%\nN10 M30\n%\n"


@pytest.mark.parametrize(
    "data",
    [
        "%\nO1000 (ДЕТАЛЬ)\nG0 X1\n%\n".encode("cp1251"),
        b"\xef\xbb\xbf" + "%\nO1000 (ДЕТАЛЬ)\nG0 X1\n%\n".encode(),
    ],
    ids=["cp1251", "utf-8-bom"],
)
async def test_saving_keeps_the_encoding(tmp_path: Path, data: bytes) -> None:
    source = tmp_path / "part.nc"
    source.write_bytes(data)
    expected = data.replace(b"G0 X1", b"N5 G0 X1")
    app = NctabApp(path=source)
    async with app.run_test() as pilot:
        app.editor.insert("N5 ", (2, 0))
        app.mark_modified()
        app.action_save()
        assert source.read_bytes() == expected
        app.action_save_as()
        await pilot.pause()
        await pilot.press(*"copy.nc", "enter")
        await pilot.pause()
    assert (tmp_path / "copy.nc").read_bytes() == expected
