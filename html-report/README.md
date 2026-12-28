# report

The `report` plugin renders self-contained HTML reports and slide decks from fixed templates.

## Why

A clean page or slide deck is easier to send people than a chat transcript.

## How it works

Each skill renders content you already have into one self-contained HTML file from its template, `skills/<skill>/template.html`. The file ends with the template version it was made with.

Every colour the templates use is a CSS token in one file, `theme/palette.css`. The default is neutral: graphite text and lines, a steel-blue accent, and green, amber and red status colours that keep WCAG AA contrast on their tints. Each template embeds the default between `/* palette.css start */` and `/* palette.css end */`, so a template renders on its own.

## Install

Claude Code

```text
/plugin marketplace add https://github.com/alarich/marketplace
/plugin install report@ai-dev-tools
```

GitHub Copilot CLI

```sh
copilot plugin marketplace add https://github.com/alarich/marketplace
copilot plugin install report@ai-dev-tools
```

Codex

```sh
codex plugin marketplace add https://github.com/alarich/marketplace
codex plugin add report@ai-dev-tools
```

Register the marketplace once per client. Start a new session after installation.

## Usage

- `structured-report`: an indexed page for write-ups, handovers, runbooks and assessments.
- `stylized-report`: a linear, figure-led page with inline SVG charts for data-led reads.
- `structured-presentation`: a 16:9 slide deck for a projector or TV.

The current templates fit wide report content on mobile and reflow deck tables for print. Generated links for slides without IDs use `#slide:N`.

## Configuration

The templates work with the bundled palette. To customize colours, initialize a user palette with Python 3.12 or later and edit it:

```bash
python3 <plugin root>/scripts/palette.py init   # creates a copy if absent and prints its path
python3 <plugin root>/scripts/palette.py path   # prints the palette in effect
```

The plugin root is `~/.claude/plugins/cache/ai-dev-tools/report/<version>/` in Claude Code, `~/.copilot/installed-plugins/ai-dev-tools/report/` in Copilot CLI and `~/.codex/plugins/cache/ai-dev-tools/report/<version>/` in Codex.

The user palette is looked up in this order (Linux and macOS; Windows is not supported):

1. `$AI_DEV_TOOLS_CONFIG_HOME/report/palette.css`
2. `${XDG_CONFIG_HOME:-$HOME/.config}/ai-dev-tools/report/palette.css`
3. the plugin default, `theme/palette.css`

A user palette may set only the tokens it changes, for example `:root{--accent:#7A4E2D;}`. The skills run `palette.py apply FILE.html` after writing a page. It writes the default block and then your palette between the markers, so tokens you leave out keep their default. It refuses a palette that contains `<`. It requires a regular HTML file with the markers and replaces the file only after writing the complete update.

## Data

Each skill writes standalone HTML to the chosen file. The plugin keeps no managed database or history. Where the client has the Artifact tool, as Claude Code does, the skill publishes the file, which uploads it to Claude. Request local-only output to keep it on disk. In other clients you get the path of the file.

## Limits

The palette helper needs a generated file with the palette markers intact. The component CLI takes JSON from a regular file or an inline argument. Chart counts and totals must be finite numbers.

## Development

Run `devtools/validate --plugin report` from the marketplace root. The suite in `tests/html-report/` checks the templates, component scripts and palette.
