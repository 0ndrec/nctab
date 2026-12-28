# Editor

```bash
nctab edit part.nc
nctab part.nc          # the same thing
```

## Layout

```
┌ nctab  OP20.nc  fanuc-mill  LN 412  G90 G17 G41 T12  *modified ┐
├──────────────┬─────────────────────────────────┬───────────────┤
│ Outline/Files│ Editor                          │ Inspector     │
├──────────────┴─────────────────────────────────┴───────────────┤
│ status / diagnostics                                           │
└────────────────────────────────────────────────────────────────┘
```

- **Left panel** — two tabs: the outline of tool sections, and the programs in your
  G-code folder (see `directory` in [Configuration](configuration.md)).
- **Editor** — always in insert mode, so no binding is a plain character.
- **Inspector** — decodes the word under the cursor and shows the modal state in
  effect on that line. Its descriptions come from the active machine profile, so a
  custom profile teaches it new codes. The top line is the spindle indicator:
  `↻ CW` after `M03`, `↺ CCW` after `M04`, `■ STOP` after `M05`, `M19`, `M02` or
  `M30`, followed by the active `S` value.

Opening another file is refused while the buffer has unsaved changes: save with
`Ctrl+S`, or press `Ctrl+R` to discard them and open anyway.

`F12` saves under a new name (`Ctrl+Shift+S` too, in terminals that can send it).
The field starts with the current path and its file name selected, so typing a
name keeps the folder; a relative name is taken from the current file's folder, or
from the G-code folder for a new buffer. Replacing another existing file needs a
second `Enter`. The new file becomes the open one, and keeps the original's
encoding. `Ctrl+S` on a buffer with no file name asks for one the same way.

## Key bindings

| Key | Action |
|---|---|
| `Ctrl+F` | Find: text, regex, address word, or G/M code |
| `F3` / `Shift+F3` | Next / previous match |
| `Ctrl+H` | Find and replace with preview |
| `Ctrl+G` | Go to line, or `N120` for a block |
| `F4` / `Shift+F4` | Next / previous tool change |
| `F5` / `Shift+F5` | Next / previous motion block |
| `Ctrl+B` + letter | Set bookmark |
| `Ctrl+J` + letter | Jump to bookmark |
| `Ctrl+N` | Renumber |
| `Ctrl+T` | Shift, scale, mirror or rotate |
| `F2` | Insert snippet |
| `F9` | Toggle outline / file list |
| `Ctrl+O` | Focus left panel |
| `Ctrl+P` | Command palette |
| `Ctrl+S` / `Ctrl+Q` | Save / quit |
| `F12` | Save as |
| `F1` | Key reminder |

## Find and replace

`Ctrl+F` and `Ctrl+H` open the same dialog. Search modes: plain text, regular
expression, address word, or G/M code.

- The match count and a list of matches (line and block number) update as you type;
  selecting a row jumps to it. All matches are highlighted in the buffer.
- **Address mode** needs no typing: pick an address from the ones the program uses,
  then one of the values it actually takes (`F300` vs `F300.` is visible).
- **Replace** previews every change using the same code that performs the edit.
  Rows can be toggled with `Space`, or in bulk with **All** / **None**.

Transforms invoked from the editor (`Ctrl+N`, `Ctrl+T`, replace) run the same
functions as the CLI, so results are identical.
