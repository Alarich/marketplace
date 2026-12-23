# Maintaining structured-presentation

For whoever edits the skill or its templates, not for generating a deck.

## Changing the template bumps the version

Never edit a released `template-vX.Y.html` in place.

1. Choose the next template version, e.g. v0.1 → v0.2. Template versions have no patch level: every release bumps Y, and X moves only when existing decks' slide markup stops working.
2. Write the new template to **both** `template-v<new>.html` (the new pinned history file) **and** `template.html` (active = latest). The previous `template-v<old>.html` stays untouched; it is the preserved copy of the prior active template.
3. In the new template, bump the version in the authoring-guide comment and in the `footer.docfoot` stamp on the closing slide.
4. In `SKILL.md`, bump the "Template version" line, add the new file to its "Currently:" list, and update the version in the Rules stamp example, the static-check snippet's example version and template path and the Language section's Estonian stamp example.
5. Bump the skill `version` in the `SKILL.md` frontmatter (minor for a template release) and the plugin `version` in `.claude-plugin/plugin.json`, and add a matching `## <version>` section to the skill's `CHANGELOG.md` describing the template change.
6. Re-check the template in a browser at 1920×1080, 1366×768 and 390×844: no console errors, no horizontal page scroll, and pressing O flags no example slide as overflowing.

## Instruction-only changes

Every change to `SKILL.md` or its references bumps the skill `version` (patch) and the plugin `version`, and gets a `## <version>` section in `CHANGELOG.md`. The template version stays as it is.

## Palette

Every colour lives in `theme/palette.css` at the plugin root: one `:root` block of tokens shared by structured-report, stylized-report and structured-presentation. Each active template embeds that file verbatim between `/* palette.css start */` and `/* palette.css end */`, ahead of all other CSS, so the template renders on its own. `scripts/palette.py apply` rewrites only that block, with the default followed by the user palette.

- To change a default colour, edit `theme/palette.css`, then release a new template version of all three skills with the new block embedded (the tests compare each embed with the file byte for byte).
- A new colour becomes a new token in `theme/palette.css` with a short comment. Template and component CSS refer to tokens only; no hex or `rgb()` values outside the palette block.
- Keep the palette free of em dashes, URLs and markup: the deck's static check and the demo test scan the whole page.

## What the repo checks

`tests/html-report/run.sh` checks that `template.html` is byte-identical to the latest `template-vX.Y.html`, that the embedded palette equals `theme/palette.css`, that no colour value sits outside the palette block, and that `palette.py` applies and merges a user palette without touching the rest of the deck. It does not check the version strings or open the template in a browser; step 6 above is manual.
