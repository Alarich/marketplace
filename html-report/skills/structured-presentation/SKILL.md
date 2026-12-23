---
name: structured-presentation
version: 2.4.0
description: Renders content that already exists as a single self-contained 16:9 HTML slide deck for a projector or TV, from a versioned template, validates it, and publishes it as an Artifact. Use when the material will be shown on a big screen rather than read. Gathers nothing and proposes no structure; content, order and story come from the caller. For a document people will read and scroll, use structured-report instead.
when_to_use: "Trigger phrases: 'presentation', 'slides', 'deck', 'for the meeting', 'big screen', 'present this'."
argument-hint: "[--template-version vX.Y] [CONTENT-SOURCE or DECK-PATH to update]"
---

# Structured presentation

**Template version: v0.5.** Stamp the version of the template actually used and the generation datetime on the closing slide (see Rules).

Produce one self-contained `.html` file from a versioned template (see Template versioning). The deck is 16:9 slides (`section.slide`), one visible at a time, with the shared report palette, boxes, tags, pills and tables scaled for reading at a distance. A thin progress line runs along the top edge; the slides have no table of contents. The deck is light only; there is no dark mode.

`$ARGUMENTS` carries `[--template-version vX.Y]` followed by the content to render (a file, a generator script, or material already in the session) or the path of an existing deck to update. Parse it as described under Template versioning.

## When to use it

Use it when the output will be **presented**: shown on a projector, a meeting-room TV or a shared screen, with someone talking over it.

Use **structured-report** instead when the output will be **read**: anything someone scrolls and returns to.

Do not use it for:

- **A format the user named,** such as a `.pptx` file or hosted slides. Their words win.
- **Apps, tools or dashboards.** A deck is linear; interactive pages need something else.
- **Research that has not happened yet.** This skill renders; it does not investigate.

## Inputs

- **This is a rendering skill.** Content, order and story are the caller's. The skill renders what it is given into the template's layouts and validates the result. It does not gather material, propose an outline, reorder slides or add slides of its own. If there is nothing substantive to render, ask what to include. Never emit a deck of placeholders.
- **Auto-invoked or explicit.** The agent applies it from its `description`; the user can also call `/structured-presentation …` directly.
- **Maintaining the skill.** Template edits follow the bump-and-preserve procedure in [references/maintaining.md](references/maintaining.md). Every change, to the template or the instructions, bumps the skill `version` and gets an entry in [CHANGELOG.md](CHANGELOG.md).

## Resolving template paths

The templates ship inside this plugin, next to this `SKILL.md`. When the skill runs, the working directory is the consuming project, not the skill folder, so never read a bare `template.html`. Always resolve from the plugin root:

```text
${CLAUDE_PLUGIN_ROOT}/skills/structured-presentation/template.html
${CLAUDE_PLUGIN_ROOT}/skills/structured-presentation/template-vX.Y.html
```

Claude Code exports `${CLAUDE_PLUGIN_ROOT}` for the active plugin. Expand it (e.g. `cat "${CLAUDE_PLUGIN_ROOT}/skills/structured-presentation/template.html"`) to read the chosen template.

## Template versioning

The skill folder keeps every released template, so any deck can be reproduced or pinned:

- `template.html` is the active template, always a byte-identical copy of the latest version. It is the default.
- `template-vX.Y.html` is each released version, kept forever. Currently: `template-v0.1.html`, `template-v0.2.html`, `template-v0.3.html`, `template-v0.4.html` and `template-v0.5.html`.

Arguments:

- `--template-version vX.Y` (aliases: `--version`, `template=vX.Y`, or plain "use v0.1") generates from `template-vX.Y.html`. If that file does not exist, list the available `template-v*.html` files and ask which to use; with no user present, print that list and stop.
- Omitted: use `template.html`.
- The rest of `$ARGUMENTS` is the content to render, or the path of an existing deck to update.

**Changing the template MUST bump the version.** Never edit a released `template-vX.Y.html` in place; see [references/maintaining.md](references/maintaining.md).

## How to use

1. **Generate, never hand-edit.** Write a small generator script, or a source file plus a script, that the caller controls. It reads the content, fills the template's slide markup and writes the `.html`. Fixes go into the generator or the source, then regenerate. Nobody edits the output HTML by hand.
2. **Read the chosen template** from `${CLAUDE_PLUGIN_ROOT}/skills/structured-presentation/` and reuse its `<style>` and `<script>` blocks unchanged. Do not invent a layout.
3. **Set `<html lang>`** to the deck's language (`en`, `et`, …) and `<title>` to a short, distinctive name.
4. **Render the caller's slides in the caller's order,** one `<section class="slide LAYOUT">` each, using the vocabulary below. Delete unused example slides. If you reuse example markup, replace all its placeholders before removing its `data-template-example` attribute.
5. **Escape source material** before inserting it (see Escaping source material).
6. **Stamp the closing slide** with the template version and the real generation datetime (see Rules).
7. **Save** with a descriptive kebab-case filename, e.g. `quarterly-review-deck.html`.
8. **Apply the palette** as the generator's last step: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/palette.py" apply FILE.html` (see Palette). It rewrites only the block between the palette markers, so the rule against hand-editing the output still holds. Without python3, replace the entire CSS between the palette markers in the first style block with the contents of the bundled `theme/palette.css`, followed by the current user palette if present. Rebuild that block on every run.
9. **Run the checks** in Validation, fix every finding in the generator or the source, then regenerate.
10. **Publish as an Artifact** (see Publishing as an Artifact) as the final step.

## Palette

Every colour comes from one palette of CSS tokens. The plugin default (neutral graphite with a steel-blue accent) is `${CLAUDE_PLUGIN_ROOT}/theme/palette.css`, and each template embeds it between `/* palette.css start */` and `/* palette.css end */`. A user palette overrides it:

```text
$AI_DEV_TOOLS_CONFIG_HOME/report/palette.css                      (first existing file)
${XDG_CONFIG_HOME:-$HOME/.config}/ai-dev-tools/report/palette.css  (fallback; Linux and macOS)
```

Use an absolute config path or a leading `~/` in `AI_DEV_TOOLS_CONFIG_HOME`. The bundled palette is used if neither user file exists.

`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/palette.py" init` creates a copy of the default if absent and prints the path; `palette.py path` prints the palette in effect. A user palette may set only the tokens it changes; the others keep their default. `palette.py apply FILE.html` writes the default and then the user palette between the markers. A deck therefore carries the colours that were in effect when it was generated, and re-running `apply` after a palette edit restyles it.

The deck maps `--text`, `--muted` and `--line` onto the darker `--deck-text`, `--deck-muted` and `--deck-line` tokens for reading at a distance, so set those three to restyle slide text and lines.

## Component vocabulary

The template already styles these. Slide layouts, as a class on `section.slide`:

- **`title`**: `h1` deck title and `p.byline` (presenter, role or team, date). Nothing else.
- **`statement`**: one big number `p.big` *or* one big sentence `p.say`, plus `p.caption`.
- **`kpis`**: `header` + `div.body > div.tiles` with 2 to 4 `div.tile`, each holding `.v` (value), `.l` (label) and `.s` (sub-label). Tile variants `ok`, `warn`, `crit` colour the value and top edge. A progress meter may sit under the tiles.
- **`intro`**: `div.split` holding `ul.points` (about 5 short points) beside a `figure.chart`, then `dl.facts` and a `p.fn`. Fact cells are `<div><dt>label</dt><dd>value<small>context</small></dd></div>`, 4 per row by default; `style="--fc:5"` gives 5.
- **`chart`**: `div.panels` with two panels, each an `h3` and a `figure.chart`. See Chart conventions.
- **`rows`**: comparison rows in `div.rows`: `div.h` header cells, then one `div.row` per item with `.n` (name), `.bar` and `.d` (short text). In `.bar`, `i` is the fill as a width % of the cap. An optional `i.ghost` placed first draws a reference bar behind it, `i.hi` adds a low–high range, and `b` is the label: `left:` beside a short fill, or `b.in` inside a long one. The overflow check flags a label its bar clips. A value over the cap gets `bar cap`, `width:100%` and a `b.in` label that says so; the end is hatched. `row ours` highlights one row. State the cap in the header or a `p.fn`.
- **`table`**: one compact table inside `div.scroll`. Use `class="num"` on numeric cells; they don't wrap, so put a qualifier on a second line in `span.meta`. `tr.hl` highlights one row.
- **`bullets`**: `header` + `div.body > ul`. `span.meta` inside an `li` adds a muted second line. `div.cards` also lives here: a 2×2 grid, each `div.card` with `h3`, `p.three` and a short `p`.
- **`two-col`**: `div.cols` with two `div.col` (`for` = green, `against` = red, or plain), each with an `h3` and a short `ul`. `div.cols.plain` holds up to four callout boxes in a 2×2 grid.
- **`divider`**: a section break with `h1` and up to 4 KPI `div.tile` in `div.tiles`; no header.
- **`closing`**: `h2` (the ask, or "Questions?"), a contact `p`, an optional `p.link` line, and the stamp `footer.docfoot`.

Every slide except `title`, `statement`, `divider` and `closing` starts with `<header><h2>Title</h2></header>` and nothing else in the header.

Helpers and components:

- **`p.meta`** is the one status or notice line on a slide, placed above its table or chart.
- **`p.fn`** is the footnote at the slide bottom (the last child of `div.body` sinks there), for method, sources and caveats. Put several notes in one `p.fn`, separated by `<br>`.
- **`div.split`** puts main content left and `div.side` right, at 3:2; `split even` makes it 1:1.
- **`.strip`** is a foot strip, e.g. `<b>Ask</b>` with a one-line note.
- **Callout boxes** `<div class="box VARIANT"><b class="t">Label</b> …</div>`: `decision`, `open` (owner and due date), `gotcha` (trap or risk), `client` (external dependency), or plain `box`. Use them for decisions and risks, not to explain the slide.
- **Inline tags** `<span class="tag ok|warn|crit|new">…</span>` and **pills** `<span class="pill">label</span>`.
- **Progress meter** `<div class="progress"><span style="width:60%;background:var(--ok)">60% done</span><span style="width:40%;background:var(--dim);color:var(--ink)">remaining</span></div>`.
- **Speaker notes** `<aside class="notes">…</aside>`, optional, go last in a slide and stay hidden until N. Translate the label with `data-notes-label` on `main.deck`.
- `<code>` inline; `<pre><code>` only when code is the point of the slide.

The template has built-in presenter controls: ←/→, PageUp/PageDown, Space/Shift+Space, Home/End, click or tap (the left third goes back, the rest forward), and swipe on touch. Clicks and navigation keys inside a table or code block that scrolls don't change the slide. The URL shows an encoded `#id` for a named slide and `#slide:N` for a numbered position. Legacy `#N` links still resolve to an ID first and a position second. O or Esc toggles the overview grid; click a tile to jump. F toggles fullscreen, N speaker notes. Printing (or "Save as PDF") gives one 16:9 landscape page per slide.

## Chart conventions

- **Inline SVG** inside `figure.chart`, with every size in the `viewBox` so it scales with the slide. `font-size` attributes in viewBox units are fine.
- **Colours only from the tokens,** through the template's chart classes: `axis`, `grid`, `tick` (tick labels), `label` (axis titles), series strokes `s1` (accent), `s2` (muted), `s-ok`, `s-warn`, `s-crit`, and bar fills `bar1`, `bar2`. No hex colours in chart markup.
- **Every axis is labelled** with an axis title (`text.label`, the y title rotated) and at least the end ticks.
- **Uncertainty band:** one `polygon.band` whose points run along the high series left to right, then back along the low series right to left. Draw it before the central series line so the line sits on top. The band uses the accent at low opacity; say what the band spans in a `p.fn`.

## Writing rules

- **Headers are two or three words.** Method and caveats go in `p.fn`, status in one `p.meta` line.
- **Footnotes are expected.** The overflow check bounds slide density, not a bullet count: split a slide when the check says so. Never shrink fonts to make content fit.
- **Legends and metric glossaries only when asked,** or when a chart or table uses terms the audience would not know (industry metrics, abbreviations). Otherwise no legend line.
- **Cross-references by slide title only,** never "previous slide", "next slide" or a slide number, because slides get reordered. Link with `href="#id"` to a slide's `id`.
- **The story is the caller's.** Keep their slide order and wording; flag a problem rather than restructure.

## Rules

- **Stamp (required):** exactly one `<footer class="docfoot">Generated with structured-presentation v0.5 · 2026-10-08 14:05</footer>`, on the closing slide only. The version must match the template actually used. Get the datetime at generation (`date '+%Y-%m-%d %H:%M'`) and refresh it on every regeneration.
- **Sizes stay in slide units.** Every size in the template is a multiple of `--u` (1% of the slide height). Don't add `px`, `em` or `rem` font sizes or inline `font-size` styles.
- **Fully self-contained.** Inline all CSS and JS; no external stylesheets, fonts, CDNs or remote images. Embed images as `data:` URIs and keep them small.
- **Light only.** Colours come from the palette tokens (see Palette). Don't hard-code hex colours in slide markup, and don't add a dark theme or a theme toggle.
- **No horizontal page scroll** at any width. Below 760px the template stacks each slide's content; don't remove the media queries.
- **When updating an existing deck,** change its generator or source and regenerate. Keep its template version unless asked to upgrade.

## Validation

Every check passes before publishing.

- [ ] No em dashes anywhere (U+2014).
- [ ] All template fields are filled and no slide retains `data-template-example`. Check required fields in the generator before inserting caller content, which may contain the same literals as the examples.
- [ ] `<html lang>` is set to the deck's language.
- [ ] Every in-deck `href="#..."` resolves to a slide `id`, an id inside a slide, or a slide position (`#slide:2` or the legacy `#2`), and every other link is `https:`, `http:` or `mailto:`.
- [ ] Exactly one stamp, on the closing slide, with the version of the template used and a fresh datetime.
- [ ] No dark-mode remnants (`data-theme`, `prefers-color-scheme`, a theme toggle) in styles, scripts or attributes; slide text may mention them.
- [ ] The overflow pass reports zero overflowing slides.

Static checks (pass the deck and the template version used):

```bash
python3 - deck.html 0.5 <<'EOF'
import re, sys
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import unquote
path, ver = sys.argv[1:3]
strip = lambda h: re.sub(r"<(script|style)\b.*?</\1>|<!--.*?-->", "", h, flags=re.S)
s = open(path, encoding="utf-8").read()
text = strip(s)
slides = re.findall(r'<section\b(?=[^>]*\sclass="slide(?:\s|"))[^>]*>.*?</section>', text.split("</main>")[0], re.S)
class LinkAttributes(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.hrefs, self.styling = set(), [], []
    def handle_starttag(self, tag, attrs):
        self.styling.extend(f"{name}={value}" for name, value in attrs
                            if name in ("style", "media") or name.startswith(("on", "data-theme")))
        self.ids.update(value for name, value in attrs if name == "id" and value)
        self.hrefs.extend(value for name, value in attrs if name == "href" and value is not None)
body = LinkAttributes()
body.feed(text)
slide_markup = LinkAttributes()
slide_markup.feed("".join(slides))
ids, hrefs = slide_markup.ids, body.hrefs
bad = []
if "\u2014" in s: bad.append("em dash")
if any("data-template-example" in sl.split(">", 1)[0] for sl in slides): bad.append("template example left")
if not re.search(r'<html\b[^>]*\s+lang\s*=\s*(["\'])([A-Za-z]+(?:-[A-Za-z0-9]+)*)\1', s, re.I):
    bad.append("<html lang> missing or malformed")
def slide_position(h):
    value = re.fullmatch(r"#slide:([1-9][0-9]*)", h)
    return value and 1 <= int(value[1]) <= len(slides)
def frag(h):
    try: return unquote(h[1:], errors="strict")
    except UnicodeDecodeError: return None
bad += [f"href {h} unresolved" for h in hrefs if h.startswith("#") and (f := frag(h)) not in ids
        and not slide_position(h) and not (f and re.fullmatch(r"[0-9]+", f) and 1 <= int(f) <= len(slides))]
bad += [f"href {h} not https, http, mailto or #" for h in hrefs if not re.match(r"(https?:|mailto:|#)", h, re.I)]
footer = r'<footer\b[^>]*\sclass="docfoot"[^>]*>(.*?)</footer>'
footers = re.findall(footer, text, re.S)
closing = slides and "closing" in re.search(r'class="([^"]*)"', slides[-1])[1].split()
stamp = None
if len(footers) == 1 and closing and re.search(footer, slides[-1], re.S):
    stamp = re.search(r"structured-presentation v([0-9.]+) · (\d{4}-\d{2}-\d{2} \d{2}:\d{2})$", unescape(footers[0]).strip())
if not stamp or stamp[1] != ver:
    bad.append("missing or incorrect stamp in the closing footer")
else:
    try: datetime.strptime(stamp[2], "%Y-%m-%d %H:%M")
    except ValueError: bad.append("invalid stamp datetime")
code = [m[0] for m in re.finditer(r"<(script|style)\b.*?</\1>", s, re.S)]
if re.search(r"data-theme|prefers-color-scheme|color-scheme:\s*dark", "\n".join(code + body.styling)): bad.append("dark-mode remnant")
print("\n".join(bad) or f"static checks ok; stamp {stamp[2]}"); sys.exit(bool(bad))
EOF
```

Confirm the printed stamp datetime is from this generation.

**Overflow pass:** open the deck at 1920×1080 and press O. An overfull slide, or one with a table or code line wider than its block, gets a dashed red outline and a `slide N overflows; split it` console warning. Headless, with Playwright: load the file at a 1920×1080 viewport, press `o`, and count `document.querySelectorAll('section.slide.too-full').length`; it must be 0, with no console errors. If no browser is available, say the overflow pass was not run.

## Escaping source material

Content pasted from tickets, logs, code, spreadsheets or user input can break the deck or inject markup into a shareable page. Convert `&`, `<`, `>`, `"` and `'` to entities before inserting it (the generator does this), and put any code or log snippet inside `<pre><code>` with its contents escaped. Emit raw HTML only for the template components you author on purpose. Entity escaping does not make a URL safe: put only `https:`, `http:` or `mailto:` URLs, or an in-deck `#id`, in an `href`, and drop any other scheme (`javascript:`, `data:`). The static check rejects other schemes.

## Publishing as an Artifact

Claude Code has no auto-artifact panel. When the `Artifact` tool is available, every deck is published: call it with the `.html` path as the final step and hand back the returned URL as the primary result.

- **Publish by default; don't ask.** Skip only when the user opts out ("local file only", "don't publish") or the sensitive-material exception applies.
- **Except when the material is sensitive.** Publishing uploads the deck to claude.ai and gives it a URL. An explicit `/structured-presentation` carries consent; an auto-routed request ("make slides for the meeting") does not. When the content is something the user treated as confidential (customer or personal data, incident detail, security findings, figures marked internal), save the file locally, hand back the path, and offer the hosted link instead of taking it.
- **Opening a local file:** work out the platform first, then open the saved file directly; no copy is needed. WSL (`$WSL_DISTRO_NAME` is set, or `/proc/version` mentions microsoft): the browser runs on Windows, so pass a file URL with the distro in it, `cmd.exe /c start chrome "file://wsl.localhost/$WSL_DISTRO_NAME$(realpath FILE.html)"` (`explorer.exe` with the same URL uses the default browser); a backslash `\\wsl.localhost\...` path passed to `start` does not open. macOS: `open FILE.html`. Other Linux with a desktop: `xdg-open FILE.html`. No display (SSH, container, headless): don't try; give the path.
- **Without the tool,** return the local file path and say it was not published.
- **Same path, same URL.** Re-publishing the same file path redeploys to the same URL, so a shared link survives regeneration. From a fresh session, pass the artifact's URL to update it.
- **Self-contained by rule.** The artifact host allows scripts from `cdnjs.cloudflare.com` and `cdn.jsdelivr.net/npm` and stylesheets from Google Fonts; the template needs none of them, and inlining keeps the local file identical to the published page.
- **Icon and title.** On the first publish, pass a generic one-word `icon` such as `slides`; omit it on redeploys. Keep `<title>` stable.
- **Default-private.** The user shares it from claude.ai's own share control.

## Language

Write the deck in the language the user asks for; with no instruction, use the language of the request. Estonian is fully supported:

- Set `<html lang="et">` so hyphenation and screen readers behave.
- The file is UTF-8 (`<meta charset="UTF-8">` is in the template). Write õ, ä, ö, ü, š and ž as literal characters, not entities, and never strip them to o, a or u.
- Use Estonian typography: „lower-upper quotes“, a decimal comma (`12,5 %`), a space as the thousands separator (`1 250`), dates as `05.10.2026` or `5. oktoober 2026`, and an en dash for ranges (`9–17`).
- Translate the template's fixed strings too: "Questions?" becomes „Küsimused?“, `data-notes-label="Esitaja märkmed"`, and the stamp may read `Koostatud: structured-presentation v0.5 · 2026-10-08 14:05` as long as it keeps the version and datetime.
