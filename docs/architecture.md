# Architecture

## Package layout

```
src/nctab/
├── cli.py          # cyclopts entry point; maps NctabError to exit codes
├── app.py          # Textual application
├── config.py       # layered configuration
├── errors.py       # exception hierarchy (exit_code per class)
├── core/           # model, parser, formatter, modal state, file I/O
├── geom/           # arc and transform math
├── ops/            # pure transforms and reports (shift, scale, find, stats, …)
├── check/          # validation rules and diagnostics
├── diff/           # NC-aware normalisation and comparison
├── profiles/       # machine profile loader + built-in *.toml
├── snippets/       # snippet loader + built-in *.toml
├── tui/            # editor widgets and dialogs
└── dnc/            # serial/DNC transfer (optional `dnc` extra, reserved)
```

Dependency direction (lower layers never import higher ones):

```
cli / app / tui
      │
ops · check · diff
      │
core · geom ── profiles
      │
    errors
```

## Design rules

- **Byte-exact round-trip.** A `Line` is a sequence of tokens covering every source
  byte. Lines an operation does not change are written back unchanged.
- **`Decimal`, never `float`.** The exponent of each parsed number is kept, which
  is how *preserve-original* formatting reproduces the source style.
- **Immutable model.** Operations are pure functions
  `apply(program, spec, profile) -> OpResult`; they return a new `Program` and the
  indices of changed lines (used for undo and highlighting).
- **One implementation.** The TUI builds specs and calls the same `ops.*` functions
  as the CLI. No transform logic lives in `tui/` or `app.py`.
- **The parser does not raise.** Suspicious input becomes a `ParseIssue`; modal
  semantics live in `core.state`, validation in `check`.
- **Check rules are isolated.** Each rule is a `check.rules.Rule` subclass with a
  stable `code`, registered in `RULES`. It sees the program one line at a time
  (`line(ls)`, then `end(last)`), so `check` is one streaming pass whatever the
  number of rules. Rules never modify or raise.
- **Safe writes.** `core.io` writes `<file>.tmp` then `os.replace`; the detected
  encoding (UTF-8, UTF-8 BOM, cp1251, latin-1) is preserved.

## Large programs

CAM output runs to millions of lines, so every path is built to cost about what
the text costs, and to repeat no work:

- **`Program` stores text, not tokens.** It holds the source lines and their
  terminators; `program[i]` / `program.lines` parse a line when it is read. Parsing
  goes through `core.parse.Dialect`, which memoises whole lines by text (CAM
  programs repeat a lot) and interns tokens, so `G01` is one object however many
  lines carry it. `with_changes` / `with_raw_changes` share every untouched line's
  text with the original.
- **Fast tokeniser with a reference behind it.** A profile-specific regex splits
  ordinary lines (words, spaces, comments) in one C call; anything it does not cover
  goes to `_tokenize_slow`, the reference tokeniser, so both always agree
  (`tests/test_scale.py` checks it). `Dialect.outline` answers "blank? block number?
  comment spans?" without building tokens at all, for text search.
- **Look at the text before parsing it.** Operations, `find`, the outline and the
  editor's tool/mode stops first test the raw line (`"T" in raw`, a regex
  `search`) and parse only the lines that can matter.
- **One pass.** `stats` and `check` walk the program once; state is carried by
  `core.state.apply_line`, which shares unchanged state objects.
- **Diff that stays linear.** `diff.seq` hands inputs up to 10⁶ line pairs to
  difflib (so small diffs are exactly what they always were) and splits larger
  ones at rare common lines (patience/histogram style), so repetitive programs no
  longer go quadratic. A comparison is computed once per command.
- **An editor without O(n) per keystroke.** `tui.document.NcDocument` keeps its
  text, widest line and a version counter up to date from `replace_range`;
  `NcWrappedDocument` keeps no per-line tables while soft wrap is off. The editor
  builds its `Program` once per version, takes the modal state from a
  `core.state.StateIndex` (a snapshot every 256 lines, dropped from the edited row
  down), applies operations as one edit covering only the changed lines, and
  redoes an active search after typing pauses on big files.

The next step up would be a compiled tokeniser (mypyc or a small native module);
the Python one is now bound by object creation, about 1 µs per new word.

## Exit codes

Defined in `errors.py`:

| Class | Code |
|---|---|
| `ProgramError` | 1 |
| `ParseError`, `ProfileError` | 2 |
| `NcIOError` | 3 |
