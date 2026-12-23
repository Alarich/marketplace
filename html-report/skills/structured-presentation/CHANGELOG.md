# structured-presentation changelog

Newest first. Headings are the skill `version` from `SKILL.md`; every change bumps it. Template versions are `vX.Y` and move only when the template changes.

## 2.4.0

- Template v0.5 flags clipped code lines, checks fit at presentation size on phones, keeps the slide when a scrolling table or code block is clicked and prints cleanly from narrow windows and the overview; the static check now allows slide text that mentions dark mode.

## 2.3.0

- Improves mobile navigation, print spacing and palette setup.

## 2.2.0

- Checks mobile thumbnails for overflow, preserves keyboard scrolling and link activation, and validates the closing footer and generation fields.

## 2.1.0

- Keeps generated slide links unambiguous, validates escaped IDs and fits table columns in print.

## 2.0.1

- Updated the maintenance guide to use the marketplace suite at `tests/html-report/run.sh`.

## 2.0.0

- Template v0.1, the first pinned template: a light-only 16:9 deck of `section.slide` elements in slide units (`--u`), with the layouts `title`, `statement`, `kpis`, `intro`, `chart`, `rows`, `table`, `bullets`, `two-col`, `divider` and `closing`, token-based chart classes, speaker notes, keyboard, click, tap and swipe navigation, `#n` and `#id` deep links, an overview grid, fullscreen, print to one page per slide, and an overflow warning. The closing slide carries the stamp with the template version and generation datetime.
- Colours come from the plugin palette, `theme/palette.css`, embedded between `/* palette.css start */` and `/* palette.css end */`; the deck maps `--text`, `--muted` and `--line` onto `--deck-text`, `--deck-muted` and `--deck-line`. `scripts/palette.py apply` swaps in a user palette.
- The skill renders the caller's content in the caller's order from a generator script, and validates the deck with a static check and an overflow pass before publishing.
