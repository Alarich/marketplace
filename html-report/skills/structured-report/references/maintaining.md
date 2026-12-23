# Maintaining structured-report

For whoever edits the skill or its templates, not for generating a report.

## Changing the template bumps the version

Never edit a released `template-vX.Y.html` in place.

1. Choose the next version (patch for tweaks, minor for new components/structure): e.g. v0.1 → v0.2.
2. Write the new template to **both** `template-v<new>.html` (the new pinned history file) **and** `template.html` (active = latest). The previous `template-v<old>.html` stays untouched — that's the preserved copy of the prior active template.
3. Bump the "Template version" line in `SKILL.md`, add the new file to its "Currently:" list, and bump the footer version string in the new template.
4. Bump the skill `version` in the `SKILL.md` frontmatter (minor for a template release) and the plugin `version` in `.claude-plugin/plugin.json`, and add a matching `## <version>` section to the skill's `CHANGELOG.md` describing the template change.

## Instruction-only changes

Every change to `SKILL.md` or its references bumps the skill `version` (patch) and the plugin `version`, and gets a `## <version>` section in `CHANGELOG.md`. The template version stays as it is.

## Shared components

`scripts/report_components.py` and `references/components.css` are byte-identical copies of the files in stylized-report, and both templates embed `components.css` between the `/* components.css start */` and `/* components.css end */` markers. A change to either file is made in both plugins, copied into both active templates (each as a new template version), and bumps both skills.

## Palette

Every colour lives in `theme/palette.css` at the plugin root: one `:root` block of tokens shared by structured-report, stylized-report and structured-presentation. Each active template embeds that file verbatim between `/* palette.css start */` and `/* palette.css end */`, ahead of all other CSS, so the template renders on its own. `scripts/palette.py apply` rewrites only that block, with the default followed by the user palette.

- To change a default colour, edit `theme/palette.css`, then release a new template version of all three skills with the new block embedded (the tests compare each embed with the file byte for byte).
- A new colour becomes a new token in `theme/palette.css` with a short comment. Template and component CSS refer to tokens only; no hex or `rgb()` values outside the palette block.
- Keep the palette free of em dashes, URLs and markup: the deck's static check and the demo test scan the whole page.

## What the repo checks

`tests/html-report/run.sh` renders `report_components.py --demo` from both copies and runs the script's argument checks. It also checks that `template.html` is byte-identical to the latest `template-vX.Y.html`, that the embedded palette equals `theme/palette.css` and the embedded component block equals `components.css`, that no colour value sits outside the palette block, that the two copies of the shared script and CSS are identical, and that `palette.py` applies, merges and refuses palettes as documented. The version line, the "Currently:" list and the footers are not checked; update them by hand.
