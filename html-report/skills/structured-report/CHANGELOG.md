# structured-report changelog

Newest first. Headings are the skill `version` from `SKILL.md`; every change bumps it. Template versions are `vX.Y` and move only when the template changes.

## 2.3.1

- Charts make room for wide units and dense chevron captions, and small snippets exit cleanly into a closed pipe.

## 2.3.0

- Preserves copied line breaks, improves chart readability and clarifies palette setup.

## 2.2.0

- Renders proportional progress segments, announces copy results without covering snippets, and handles dense charts and invalid inputs.

## 2.1.0

- Constrains mobile content and improves chart label accuracy, sizing and input validation.

## 2.0.2

- Rejects special JSON input files and invalid chart values with a CLI diagnostic.

## 2.0.1

- Updated the maintenance guide to use the marketplace suite at `tests/html-report/run.sh`.

## 2.0.0

- Template v0.1, the first pinned template: a sticky left index (`nav.toc`) and a content column, collapsing to a top bar under 880px. Components: callout boxes, tags, pills, role chips, a progress meter, rule tables with numeric cells, an example box, blockquotes, a facts strip, chips, figures, code blocks with a Copy button, and a `.docfoot` footer stamped with the template version and generation datetime.
- Colours come from the plugin palette, `theme/palette.css`, embedded between `/* palette.css start */` and `/* palette.css end */`; `scripts/palette.py apply` swaps in a user palette. The shared component block from `references/components.css` is embedded between `/* components.css start */` and `/* components.css end */`.
- `scripts/report_components.py` generates figures as inline SVG or HTML (process strips, ordinal scales, small comparisons); it is shared byte for byte with stylized-report.
