# stylized-report changelog

Newest first. Headings are the skill `version` from `SKILL.md`; every change bumps it. Template versions are `vX.Y` and move only when the template changes.

## 2.4.0

- Template v0.5 keeps a linked chapter highlighted when it is too close to the end of the page to reach the top; charts make room for wide units and dense chevron captions, and small snippets exit cleanly into a closed pipe.

## 2.3.0

- Improves chapter selection, chart spacing and palette setup.

## 2.2.0

- Tracks visible chapters across window shapes, keeps dark-band text legible, and handles dense charts and invalid inputs.

## 2.1.0

- Refreshes chapter highlights immediately and improves chart label accuracy, sizing and input validation.

## 2.0.2

- Rejects special JSON input files and invalid chart values with a CLI diagnostic.

## 2.0.1

- Updated the maintenance guide to use the marketplace suite at `tests/html-report/run.sh`.

## 2.0.0

- Template v0.1, the first pinned template: a linear layout with three header variants (top rule, dark band, headline figure), a sticky chapter bar, numbered sections, key figures, figure and reading pairs, quotes, a recommendations table, a method section and a `.docfoot` footer stamped with the template version and generation datetime.
- Colours come from the plugin palette, `theme/palette.css`, embedded between `/* palette.css start */` and `/* palette.css end */`; `scripts/palette.py apply` swaps in a user palette. The shared component block from `references/components.css` is embedded between `/* components.css start */` and `/* components.css end */`.
- Figures come from `scripts/report_components.py` (inline SVG, stdlib Python), shared byte for byte with structured-report.
