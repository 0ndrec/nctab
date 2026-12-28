# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.2]

### Added

- Save as in the editor: `F12` (or `Ctrl+Shift+S` where the terminal sends it)
  and the command palette. Replacing another existing file needs a second
  `Enter`. `Ctrl+S` on a buffer with no file name now asks for one instead of
  refusing.

### Fixed

- Saving from the editor keeps the file's encoding: a cp1251 program (or a
  UTF-8 one with a BOM) was rewritten as plain UTF-8.

## [0.2.1]

### Changed

- Huge programs are fast. A program now keeps only its text and parses lines on
  demand through a memoising, regex-first tokeniser; `stats`, `check` and every
  transform make a single pass and skip lines that cannot matter. On a
  1 000 000-line program `stats`, `stats --no-path` and `check` peak at 220 MB
  instead of 2.0–2.5 GB, and `renumber` takes 20 s instead of 66 s.
- `diff` no longer goes quadratic on repetitive programs (100 000 lines: 0.5 s
  instead of 93 s; 1 000 000 lines: 2.3 s instead of 78 s), computes each
  comparison once, and writes diffs without the slow rich layout; `--ignore-*`
  normalisation reads each distinct line once.
- The editor no longer does work proportional to the file on each keystroke or
  cursor move: opening a 200 000-line program takes 0.6 s instead of 21 s and a
  keystroke 0.15 s instead of 12 s. Operations replace only the lines they
  change, so undo no longer stores a copy of the whole file.
- Text search reads plain lines without tokenising them, and the editor finds the
  matches to draw on a line by bisection.

### Added

- `max_block_number` in machine profiles (99999 for `fanuc-mill`, `fanuc-turn`,
  `haas-mill`); `renumber` warns when the numbers would pass it.

## [0.2.0]

### Added

- Spindle indicator in the editor's inspector: CW / CCW / STOP and the active
  `S` value for the cursor's line.

### Changed

- `M19` (orientation) and `M02` / `M30` (program end) now count as spindle stop
  in the modal state, so `check` no longer treats the spindle as running after
  them.
- CI runs the test suite on Linux, Windows and macOS.

## [0.1.2]

Same content as 0.2.0, published by mistake while renumbering that release.

## [0.1.1]

### Added

- Contributor documentation, issue and pull request templates.

### Changed

- Rewrote README; detailed guides moved to `docs/`.

## [0.1.0]

### Added

- TUI editor with outline, file browser, inspector, find & replace, bookmarks,
  snippets and command palette.
- CLI commands: `stats`, `tools`, `check`, `find`, `replace`, `renumber`, `strip`,
  `case`, `shift`, `math`, `feeds`, `scale`, `mirror`, `rotate`, `snippets`, `diff`,
  `profiles`.
- Machine profiles: `fanuc-mill`, `fanuc-turn`, `haas-mill`, `siemens-iso`,
  `generic-iso`.
- Layered configuration and versioned JSON output.

[Unreleased]: https://github.com/0ndrec/nctab/compare/v0.2.2...HEAD
[0.2.2]: https://github.com/0ndrec/nctab/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/0ndrec/nctab/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/0ndrec/nctab/compare/v0.1.1...v0.2.0
[0.1.2]: https://github.com/0ndrec/nctab/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/0ndrec/nctab/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/0ndrec/nctab/releases/tag/v0.1.0
