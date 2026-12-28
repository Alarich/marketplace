---
name: structured-report
version: 0.1.2
description: Renders content that already exists as a standalone, indexed HTML page from a versioned template and publishes it as an Artifact where the client can. Use when an unstyled written deliverable is wanted (analysis, write-up, handover, runbook, assessment, research answer); it is the default for those. Not for other named formats, apps, tools, dashboards, or a page that is just one copyable block. Gathers nothing itself; research first, then render.
when_to_use: "Trigger phrases: 'write this up', 'make a page', 'make an artifact', 'put it on a page', 'something I can send the team', 'handover', 'runbook', 'assessment', 'status page', 'write-up'."
argument-hint: "[TOPIC or REPORT-PATH to update]"
---

# Structured report

**Template version: v0.1.0.** Stamp the template version and the generation datetime into every report's footer (see Rules).

Produce one self-contained `.html` file from a versioned template. The layout is a sticky left index (`nav.toc`) beside a flexible `main` content column, centred together in `.wrap`. Under 880px the index collapses to a top bar.

`$ARGUMENTS` carries what the report should cover, or the path of an existing report to update. If that shows a literal placeholder, take it from the user's message.

## When this is the default

Any document-shaped HTML deliverable defaults to this skill unless the user asked for a particular style. That includes requests that never say "report": *make an artifact*, *put it on a page*, *write this up*, *give me something I can send the team*. If it is prose and headings that someone will read, scroll and come back to, it belongs here. The indexed layout is the default, not a special occasion.

Do not use this skill for:

- **Non-documents.** Apps, tools, games, dashboards, anything interactive. A fixed left index does not fit them.
- **Single-purpose pages** whose whole job is one copyable block or one number. A five-entry index over one code block is overhead.
- **A style the user named.** Their words win.
- **Quick, throwaway answers.** Answer inline in the conversation; don't build a document nobody asked to keep.
- **Research that has not happened yet.** This skill renders; it does not investigate. For a codebase investigation or any other research (market, policy, vendor), gather and verify the material first, with Explore agents for code, then render the findings here.

## Invocation and inputs

- **Auto-invoked or explicit.** The agent applies this skill on its own from its `description`, whenever *When this is the default* says so, not only when a request names the indexed layout. The user can also call `/structured-report …` directly. Research of any kind, including a codebase investigation, comes first; this skill presents the verified result.
- **This is a presentation skill. It does not gather content.** The report content is what the surrounding task already holds: material the user supplied, findings the agent produced this session (research, code reading, analysis), or both. Assemble and verify that content first; the skill only structures it into the versioned HTML. If there is nothing substantive to render yet, do the gathering or analysis first, or ask the user what to include. Never emit an empty shell.
- **Maintaining the skill.** Template edits follow [references/maintaining.md](references/maintaining.md). Every change, to the template or the instructions, bumps the skill `version` and gets an entry in [CHANGELOG.md](CHANGELOG.md).

## Resolving the template path

The template ships inside this plugin, next to this `SKILL.md`. When the skill runs, the working directory is the consuming project, not the skill folder, so never read a bare `template.html`. Always resolve from the plugin root:

```text
${CLAUDE_PLUGIN_ROOT}/skills/structured-report/template.html
```

If that variable appears unexpanded, the plugin root is the folder two levels above this skill's real folder, after resolving symlinks such as `.agents/skills/<name>` (`<plugin root>/skills/structured-report/`). Put that absolute path in its place in every path and command below.

## Template version

There is one template, `template.html`. Every change to it bumps its version. The procedure is in [references/maintaining.md](references/maintaining.md), and every change gets an entry in [CHANGELOG.md](CHANGELOG.md).

## How to use

1. **Read the template**, `template.html`, from `${CLAUDE_PLUGIN_ROOT}/skills/structured-report/` and copy it as the skeleton. Do not invent a new layout.
2. **Set `<title>`** to a short, distinctive name.
3. **Write the content** as `h2.sec` sections with `h3` sub-sections. Give every `h2.sec` and every linked `h3` an `id`. **Escape source material before inserting it into HTML.** Content pasted from tickets, logs, code or user input can break the document or inject markup into a shareable artifact. Convert `&`, `<`, `>`, `"`, `'` to entities, and put code and log snippets inside `<pre><code>` with their contents escaped. Emit raw HTML only for the template components you author on purpose.
4. **Build the index** (`nav.toc ol`) to mirror the headings exactly: one `<li>` per section, and `<li class="sub">` for nested headings. Every `<a href="#x">` must match a real `id`. Number them `N · Title` and `N.M Title`.
5. **Lead with the bottom line.** Section 0 is the status or executive summary, before any detail.
6. **Keep the `Last updated` badge** current.
7. **Fill the footer** with the template version and the real generation datetime (see Rules).
8. **Save** with a descriptive kebab-case filename.
9. **Apply the palette:** `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/palette.py" apply FILE.html` (see Palette). Without python3, replace the entire CSS between the palette markers in the first style block with the contents of the bundled `theme/palette.css`, followed by the current user palette if present. Rebuild that block on every run. To open the file locally, see Opening a local file below.
10. **Hand it over** (see Sharing) as the final step. With the `Artifact` tool, publish it as a shareable Claude artifact: these reports exist to circulate, so a hosted link is the preferred deliverable. Without that tool, the absolute path of the file is the deliverable.

## Sharing

When the `Artifact` tool is available, every report this skill produces is published: call it with the `.html` file path as the final step. It publishes to claude.ai and returns a `claude.ai/code/artifact/<id>` URL; hand that URL back as the primary result. In a client without the tool, hand back the absolute path of the `.html` file. That is a complete result, not a failure. The publishing rules below then don't apply.

- **Publish by default; don't ask.** The report is self-contained HTML, which is what the Artifact tool takes. Skip publishing only when the user opts out ("local file only", "don't publish") or when the sensitive-material exception below applies.
- **Except when the material is sensitive.** Publishing uploads the document to claude.ai and gives it a URL. An explicit `/structured-report` carries consent to that; a request this skill auto-routed ("write this up") does not. So when the content is something the user treated as confidential (incident detail, customer or personal data, security findings, anything they marked internal), save the file locally, hand back the path, and offer the hosted link instead of taking it. This matches the platform rule that sensitive material is built as a file and the person decides whether it gets a URL.
- **Opening a local file:** work out the platform first, then open the saved file directly; no copy is needed. WSL (`$WSL_DISTRO_NAME` is set, or `/proc/version` mentions microsoft): the browser runs on Windows, so pass a file URL with the distro in it, `cmd.exe /c start chrome "file://wsl.localhost/$WSL_DISTRO_NAME$(realpath FILE.html)"` (`explorer.exe` with the same URL uses the default browser); a backslash `\\wsl.localhost\...` path passed to `start` does not open. macOS: `open FILE.html`. Other Linux with a desktop: `xdg-open FILE.html`. No display (SSH, container, headless): don't try; give the path.
- **Default-private.** The artifact is private to the user's claude.ai account; they share it with teammates or their org from claude.ai's own share control.
- **Stable link on update.** Re-publishing the same file path redeploys to the same URL, so the share link survives edits. To update an artifact from a fresh session, pass its URL to the Artifact tool.
- **Self-contained by rule** (see Rules). The artifact host's CSP allows scripts from `cdnjs.cloudflare.com` and `cdn.jsdelivr.net/npm` and stylesheets from Google Fonts, and blocks every other external source. The template needs none of them, and inlining keeps the saved local file identical to the published page, offline included.
- **Icon and title.** On the first publish, pass the Artifact tool a one-word generic `icon` (e.g. `report`, `doc`, `chart`); `favicon` is deprecated. Omit `icon` on redeploys so the page keeps it, and keep the `<title>` stable.

## Palette

Every colour comes from one palette of CSS tokens. The plugin default (neutral graphite with a steel-blue accent) is `${CLAUDE_PLUGIN_ROOT}/theme/palette.css`, and each template embeds it between `/* palette.css start */` and `/* palette.css end */`. A user palette overrides it:

```text
$AI_DEV_TOOLS_CONFIG_HOME/report/palette.css                      (first existing file)
${XDG_CONFIG_HOME:-$HOME/.config}/ai-dev-tools/report/palette.css  (fallback; Linux and macOS)
```

Use an absolute config path or a leading `~/` in `AI_DEV_TOOLS_CONFIG_HOME`. The bundled palette is used if neither user file exists.

`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/palette.py" init` creates a copy of the default if absent and prints the path; `palette.py path` prints the palette in effect. A user palette may set only the tokens it changes; the others keep their default. `palette.py apply FILE.html` writes the default and then the user palette between the markers. A report therefore carries the colours that were in effect when it was generated, and re-running `apply` after a palette edit restyles the page.

## Component vocabulary

The template already styles these:

- **Callout boxes** `<div class="box VARIANT"><b class="t">Label</b> …</div>`: `decision`, `open` (name the owner and due date), `gotcha` (trap or risk), `client` (external dependency), or plain `box`.
- **Inline tags** `<span class="tag ok|warn|crit|new">…</span>` mark status on headings and cells.
- **Pills** `<span class="pill">label</span>` are small neutral labels.
- **Role chips** `<span class="role pm|be|fe|ux|analyst|tester|devops">Label</span>` tag an owner or discipline, coloured by role: PM and BE accent, FE and UX crit, Analyst warn, Tester ok, DevOps muted.
- **Progress meter** `<div class="progress"><span style="width:30%;background:var(--ok)">30% done</span><span style="width:70%;background:var(--dim);color:var(--ink)">remaining</span></div>` shows completion or coverage. Give each segment a width % and fill it with a palette variable. Segments default to `--on-fill` text, which reads on saturated fills like `--ok`; on a light fill such as `--dim`, set a dark `color` (e.g. `var(--ink)`) so the label stays legible.
- **Tables.** Wrap wide ones in `<div class="scroll">`. `table.rule` draws horizontal rules only; give numeric cells `class="num"` (right-aligned, tabular figures).
- **Example box** `<div class="box example">` holds a worked example apart from the rule it illustrates. Use it instead of bending `client`.
- **Quote** `<blockquote><p>…</p><cite>Who, where</cite></blockquote>` holds source material quoted verbatim, escaped.
- **Facts strip** `<div class="facts"><span><b>Label</b> value</span>…</div>` is a one-line row of context facts under a heading.
- **Chips** `<span class="chip"><i style="background:var(--warn)"></i>name</span>`, in `.chips` or grouped in `.groups`, are coloured labels for an ordered or categorical set.
- **Figures** are process strips and ordinal scales generated by the script (see Figures). `--s1` (light) and `--s2` (mid-tone) are two series colours beside `--accent`.
- **Code.** `<code>` inline, `<pre><code>` for blocks.
- `p.sub` is a subtitle, `.meta` muted small print, `<hr>` a major break, and `.docfoot` the version and datetime footer.

## Figures

Generate figures with `${CLAUDE_PLUGIN_ROOT}/skills/structured-report/scripts/report_components.py`. `--help` lists the components, and `COMPONENT --json '{…}'` prints the snippet for literal, hand-written values. Whenever a value comes from source material, write the JSON to a file with your file-writing tool, not a shell command, and pass `--json-file PATH`: an apostrophe inside inline `--json` ends the shell quote, and crafted text could run as a command. The script escapes every text argument except `figure`'s `svg`, which must be another component's output. It emits inline SVG or HTML styled by [references/components.css](references/components.css), which the template embeds between `/* components.css start */` and `/* components.css end */`; leave that block alone. Never pull in external JS or CSS for a chart. The script needs python3 3.12 or newer. If the host has none, hand-write the markup with the same component vocabulary (the classes are in components.css) and keep it inline.

A figure earns its place only when it encodes a relation the prose would need a paragraph for:

- **Process strip** (`process_strip`, variants `chevron`, `rail`, `cards`) shows who acts at each step of a flow.
- **Ordinal scale** (`ordinal_scale`, variants `ladder`, `chips`, `table`, `blocks`) shows ordered levels such as severity bands, with levels in their original order. Overlapping ranges stack their bracket labels in ladders and share headings in chip groups.
- **Small comparisons** (`hbar`, `dot_plot`, `stacked`) show a handful of counts the text argues from.
- **Quotes and facts** (`blockquote`, `facts_strip`) are a source quote with its `cite`, and a one-line strip of label and value facts.

Wrap each with `figure`, whose footnote states the source and caveat under it. Those are the script components in scope here. `tiles`, `stat_row` and `spark` are documented in the script but belong to the `stylized-report` skill, as do headline figures; a page whose argument is carried by figures should use that skill. The index rail and numbered sections stay mandatory.

## Rules

- **Footer (required):** every generated report ends with the template version and the generation datetime, e.g. `<footer class="docfoot">Generated with structured-report v0.1.0 · 2026-06-19 14:05</footer>`. The version must match the template. Get the datetime at generation (`date '+%Y-%m-%d %H:%M'`) and refresh it on every regeneration.
- **Fully self-contained.** Inline all CSS and JS; no external stylesheets, fonts, CDNs or remote images, even the ones the artifact host allows. Emoji are fine; embed images as `data:` URIs.
- **Anchors must offset.** Keep `scroll-margin-top` on `h2.sec` and `h3` so jump-links don't hide under the top edge.
- **The index is the heading tree, nothing else.** Use short labels that match the section titles.
- **Match verbosity to the material.** Make the top of each section skimmable and the rest complete. Prefer tables and boxes to walls of prose.
- **Responsive is handled** by the media query; don't remove it. The body must never scroll horizontally; use `.scroll` wrappers for wide content.
- When updating an existing report, edit it in place, bump its `Last updated`, and refresh the footer datetime. Don't restyle unless asked.
