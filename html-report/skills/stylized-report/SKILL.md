---
name: stylized-report
version: 2.4.0
description: Renders data that already exists as a linear, figure-led HTML report from a versioned template, with key figures, inline SVG charts, a recommendations table and a method section, and publishes it as an Artifact. Use for data-led reads whose argument is carried by figures (survey results, metrics, management summaries) or when the user names this style. Not for method documents, runbooks or handovers, which go to structured-report. Gathers nothing itself; research and verify the numbers first, then render.
when_to_use: "Trigger phrases: 'survey results', 'metrics report', 'management summary', 'show the numbers', 'make it visual', 'charts', 'stylized report', 'data report'."
argument-hint: "[--template-version vX.Y] [TOPIC or REPORT-PATH to update]"
---

# Stylized report

**Template version: v0.5.** Stamp the version of the template actually used and the generation datetime into every report's footer (see Rules).

Produce one self-contained `.html` file from a versioned template. The page is a linear column: a header, a sticky chapter bar, numbered sections, key figures, figures paired with their reading, a recommendations table and a closing method section. There is no index rail; the chapter bar is the navigation.

`$ARGUMENTS` carries `[--template-version vX.Y]` followed by what the report should cover, or the path of an existing report to update.

## When to use it

- **Data-led reads:** survey results, usage or delivery metrics, management summaries, any page whose argument is carried by figures rather than by prose.
- **The user names it:** "stylized report", "make it visual", "with charts".

**Use structured-report instead** for method documents, runbooks, handovers, assessments and write-ups: material that is read section by section and looked up later. Its index rail and numbered sections suit that; tiles and headline figures do not.

**Not at all** for apps, dashboards or anything interactive, or for research that has not happened yet. This skill renders; it does not gather. Every number on the page must come from data you have read and checked this session.

## Resolving paths

The templates and the component script ship inside this plugin. The working directory is the consuming project, so always resolve from the plugin root:

```text
${CLAUDE_PLUGIN_ROOT}/skills/stylized-report/template.html
${CLAUDE_PLUGIN_ROOT}/skills/stylized-report/template-vX.Y.html
${CLAUDE_PLUGIN_ROOT}/skills/stylized-report/scripts/report_components.py
${CLAUDE_PLUGIN_ROOT}/scripts/palette.py
```

## Template versioning

- `template.html` is the active template, always a copy of the latest version.
- `template-vX.Y.html` is each released version, kept forever. Currently: `template-v0.1.html`, `template-v0.2.html`, `template-v0.3.html`, `template-v0.4.html` and `template-v0.5.html`.
- `--template-version vX.Y` (or "use v0.1") generates from that pin. If it does not exist, list the `template-v*.html` files and ask; with no user present, print the list and stop. If the argument is omitted, use `template.html`.

Changing the template bumps its version; never edit a released pin. The procedure is in [references/maintaining.md](references/maintaining.md), and every change gets an entry in [CHANGELOG.md](CHANGELOG.md).

## Required sections

1. **Header:** a kicker (source, period, n), a title that states the finding, a lede of one or two sentences, `Last updated` and `data as of` (the date the numbers were pulled).
2. **Chapter bar:** one link per section, every `href` matching a section `id`.
3. **In short:** at most four key figures, then three to five key findings, each one sentence with the number that carries it.
4. **Body sections,** one per finding. Each pairs a figure with its reading (`div.pair`) and puts a footnote under the figure giving n, method and caveat. Quotes from source material go in `div.quotes` with a `cite`.
5. **Recommendations:** a `table.rule.recs` with the columns *Step*, *What the data shows*, *Proposal*, *When*.
6. **Method and limitations:** where the data came from, how it was collected and cleaned, the n behind each figure, and what it cannot show.
7. **Footer** with the template version and generation datetime.

## Generating figures

Build every chart and component with the script; do not hand-draw SVG coordinates.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/stylized-report/scripts/report_components.py" --help
python3 "${CLAUDE_PLUGIN_ROOT}/skills/stylized-report/scripts/report_components.py" hbar \
  --json '{"aria":"How often people use it","total":40,"rows":[["Daily",27],["Weekly",9]]}'
```

`--json` takes the keyword names `--help` lists for each component, or a JSON array of the positional arguments. Besides the figures, the script builds the page furniture: `chapter_bar` for the chapter bar and `numbered_heading` for each section heading. It prints an HTML or inline-SVG snippet to paste into the page.

Whenever any value comes from source material (answers, tickets, quotes), write the JSON to a file with the Write tool and pass `--json-file PATH`. An apostrophe inside inline `--json '…'` ends the shell quote, and crafted text could run as a command. Inline `--json` is for literal, hand-written values only.

The script escapes every text argument except `figure`'s `svg`, which must be another component's output. It sizes the label column from the longest label, and wraps or ellipsizes labels so they never overflow. Wrap each chart with `figure` so the footnote sits under it. `--demo` prints a page with every component, to help pick a variant. The classes it emits are styled by [references/components.css](references/components.css), which the template embeds between `/* components.css start */` and `/* components.css end */`; leave that block as it is. The script needs python3 3.8 or newer. If the host has none, hand-write the markup with the same component vocabulary (the classes are in components.css) and keep everything inline.

## Design options

Pick one option per slot and keep it for the whole page. Each line says when it fits.

**Header** (the template shows `.top`; the others are in its comment):

- `header.top`, an accent top rule, is the default and suits a page people reread.
- `header.band`, a dark cover band, suits a one-off read for a wide audience; it is loud for a working document.
- `header.headline`, a big number beside the title, fits only when one number matters more than every other.

**Key figures:**

- `tiles`: boxed figures, strong for survey results; four at most.
- `stat_row`: the same figures with hairlines only; quieter, and sits well above a chart.
- A tile with `trend`: a tile with a trend bar, which answers "and before?" without a second chart.
- `facts_strip`: one line of label and value facts, for context figures, not findings.

**Charts:**

- `hbar`: bars with count and share; the default for categories. Colour a row (`warn`, `crit`) only to mark the one the reading is about.
- `dot_plot`: lighter than bars when there are many rows or the values are close.
- `stacked`: 100 % stacked bars with counts inside and n at the end, for distributions across groups. Add the `legend`.
- `spark`: a small trend bar, mostly inside a tile.

**Process and scales,** when a finding is about a flow or an ordered set:

- `process_strip` `chevron` shows the sequence at a glance, `rail` draws secondary actor steps hollow and labelled so hand-offs stand out, and `cards` fits steps that need a word more than a label.
- `ordinal_scale` `ladder` shows order plus group brackets, `chips` shows grouped chips that read as text, `table` is complete for lookup, and `blocks` shows only the bands. Overlapping ladder brackets get separate rows. Chips preserve level order and show all group labels for a shared range.

**Prose components:** `blockquote` with `cite`, `box` (`decision`, `gotcha`, `open`, `client`, `example`), tags and pills, and `table.rule` with `td.num` for numeric columns.

## How to use

1. Verify the data first: counts, denominators, periods. Write down n for every figure.
2. Read the chosen template from `${CLAUDE_PLUGIN_ROOT}/skills/stylized-report/` and copy it as the skeleton.
3. Set a short `<title>`, the header and the chapter bar.
4. Write *In short* last, from the findings the body actually shows.
5. Generate each figure with the script, wrap it with `figure` and its footnote, and pair it with its reading.
6. **Escape source material** before inserting it: `&`, `<`, `>`, `"`, `'` as entities. The script escapes its own arguments; hand-written HTML is your job.
7. Fill the recommendations table and the method section, then the footer.
8. Save with a descriptive kebab-case filename.
9. Apply the palette: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/palette.py" apply FILE.html` (see Palette). Without python3, replace the entire CSS between the palette markers in the first style block with the contents of the bundled `theme/palette.css`, followed by the current user palette if present. Rebuild that block on every run.
10. Publish (see Sharing).

## Palette

Every colour comes from one palette of CSS tokens. The plugin default (neutral graphite with a steel-blue accent) is `${CLAUDE_PLUGIN_ROOT}/theme/palette.css`, and each template embeds it between `/* palette.css start */` and `/* palette.css end */`. A user palette overrides it:

```text
$AI_DEV_TOOLS_CONFIG_HOME/report/palette.css                      (first existing file)
${XDG_CONFIG_HOME:-$HOME/.config}/ai-dev-tools/report/palette.css  (fallback; Linux and macOS)
```

Use an absolute config path or a leading `~/` in `AI_DEV_TOOLS_CONFIG_HOME`. The bundled palette is used if neither user file exists.

`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/palette.py" init` creates a copy of the default if absent and prints the path; `palette.py path` prints the palette in effect. A user palette may set only the tokens it changes; the others keep their default. `palette.py apply FILE.html` writes the default and then the user palette between the markers. A report therefore carries the colours that were in effect when it was generated, and re-running `apply` after a palette edit restyles the page.

## Sharing

When the `Artifact` tool is available, publish the saved `.html` as the final step and hand back the URL.

- **Publish by default,** unless the user opts out ("local file only").
- **Opening a local file:** work out the platform first, then open the saved file directly; no copy is needed. WSL (`$WSL_DISTRO_NAME` is set, or `/proc/version` mentions microsoft): the browser runs on Windows, so pass a file URL with the distro in it, `cmd.exe /c start chrome "file://wsl.localhost/$WSL_DISTRO_NAME$(realpath FILE.html)"` (`explorer.exe` with the same URL uses the default browser); a backslash `\\wsl.localhost\...` path passed to `start` does not open. macOS: `open FILE.html`. Other Linux with a desktop: `xdg-open FILE.html`. No display (SSH, container, headless): don't try; give the path.
- **Except sensitive material.** An explicit `/stylized-report` carries consent to publishing; an auto-routed request does not. When the content is something the user treated as confidential (customer or personal data, incident or security detail, anything marked internal), save the file locally, give the path, and offer the hosted link instead.
- **Without the Artifact tool,** return the local path and say it was not published.
- **Default-private.** The user shares it from claude.ai.
- **Stable link.** Republishing the same file path redeploys to the same URL. From a fresh session, pass the artifact URL.
- **Icon and title.** Pass a one-word generic `icon` (`chart`, `report`) on the first publish only; keep the `<title>` stable.

## Rules

- **Footer (required):** `<footer class="docfoot">Generated with stylized-report vX.Y · YYYY-MM-DD HH:MM</footer>`, with the version actually used and the datetime from `date '+%Y-%m-%d %H:%M'`, refreshed on every regeneration.
- **Self-contained.** Inline SVG from the script and inline CSS only; no external JS, CSS, fonts or images, even the ones the artifact host allows. Embed images as `data:` URIs.
- **Numbers only from verified data.** No rounding that changes a ranking, no share without its denominator, no figure without n.
- **Each figure's caveat sits under it,** in its footnote, not only in the method section.
- **Responsive is handled.** Pairs collapse to one column under 820px. Wrap wide tables in `.scroll`; the body never scrolls sideways.
- When updating an existing report, edit it in place, bump `Last updated`, refresh the footer datetime, and keep the chosen design options.
