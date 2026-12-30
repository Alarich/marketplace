#!/usr/bin/env python3
"""Report components: HTML and inline-SVG snippets for structured-report and stylized-report.

Stdlib only, Python 3.12+. Every function returns a string. Every text argument is
HTML-escaped; the only markup argument is figure()'s `svg`, which takes the output of
another component. Colours are palette token names (see TOKENS) or #rgb / #rrggbb.
The classes used here are styled by references/components.css, which both report
templates embed after the palette tokens from theme/palette.css. This file is duplicated byte-for-byte in both plugins.
"""

import html
import itertools
import json
import math
import os
import re
import stat
import sys
import unicodedata
from fractions import Fraction

W = 540  # viewBox width of every full-width figure
LAB_CH = 7.2  # average glyph width of 13px label text, in viewBox units
CAP_CH = 6.4  # same for 11.5px caption text
LABEL_CAP = 200  # widest label column before labels wrap, then ellipsize
BASE = 4.5  # baseline offset that centres one line of 13px text on a y coordinate
TAG_Y = 11  # baseline of the small text above a figure (actor tags, group labels)

TOKENS = (
    "accent",
    "s1",
    "s2",
    "ok",
    "warn",
    "crit",
    "dim",
    "muted",
    "ink",
    "text",
    "line",
    "soft",
    "sand",
)
LIGHT = ("s1", "dim", "line", "soft")  # fills that need dark text on them
TONES = ("ok", "warn", "crit")
BOXES = ("decision", "gotcha", "open", "client", "example")
ACTOR_COLOURS = ("accent", "warn", "s2", "ok", "crit", "muted")

USAGE = """Usage: report_components.py COMPONENT (--json 'ARGS' | --json-file PATH)
       report_components.py --demo
       report_components.py -h | --help

Write ARGS to a file and pass --json-file whenever any value comes from source
material (answers, tickets, quotes): an apostrophe in inline --json ends the
shell quote. Inline --json is for literal, hand-written values only.

Prints one HTML/inline-SVG snippet to stdout. ARGS is a JSON object of keyword
arguments (or a JSON array of positional ones) for the component function.

Components (each list item is an object with these keys, or an array of the same
values in the order shown, e.g. a row {label,value,color} as ["Daily", 27, "s2"]):
  tiles            items=[{value,label,note,tone,trend,trend_color}]; every tile needs value
  stat_row         items=[{value,label,tone}]
  facts_strip      items=[{label,value}]
  hbar             rows=[{label,value,color}], aria, total=None, unit="", color="accent"
  dot_plot         rows=[{label,value,color}], aria, total=None, unit="", color="accent"
  stacked          rows=[{label,values}], segments=[{name,color,dark}], aria, n_label="n"
  spark            values=[...], color="accent", aria="Trend"
  process_strip    steps=[{label,actor}], variant=chevron|rail|cards, aria, actors={name: colour}
  ordinal_scale    levels=[{name,color,cells}], variant=ladder|chips|table|blocks, aria,
                   groups=[{label,from,to}], columns=[...]
  legend           items=[{name,color}]
  figure           svg, footnote=None, legend=None   (svg is another component's output; it is not escaped)
  blockquote       text, cite=None
  box              text, variant=None|decision|gotcha|open|client|example, title=None
  chapter_bar      chapters=[{label,href}], current=0
  numbered_heading number, title, id=None, level=2, prefix="Section"

Colours: a palette token (accent s1 s2 ok warn crit dim muted ink text line soft sand)
or #rgb/#rrggbb. Tones: ok, warn, crit. total, when given, must be a finite positive
number; shares round half up. Values in hbar, dot_plot, stacked and spark must be 0 or more; a
negative value is an error that names its row, never shown as 0.

--demo prints a self-contained page exercising every component (used by the tests).

Example:
  report_components.py hbar --json '{"aria":"Answers","total":40,"rows":[["Daily",27],["Weekly",9]]}'
"""


def usage(out=sys.stdout):
    out.write(USAGE)


# ---- helpers -------------------------------------------------------------------------


def esc(text):
    return html.escape("" if text is None else str(text), quote=True)


def _n(x):
    """A coordinate rounded to one decimal, without a trailing .0."""
    r = round(float(x), 1)
    return str(int(r)) if r == int(r) else str(r)


def _num(v):
    """A data value as the reader should see it."""
    if isinstance(v, int):
        return str(v)
    f = float(v)
    return str(int(f)) if f == int(f) else ("%.12g" % f)


def _s(text):
    """Text for display; a missing value is empty, not "None"."""
    return "" if text is None else str(text)


def _pct(part, whole):
    """A share in whole percent, rounded half up in decimal so 0.145 of 1 is 15 %."""
    if not whole > 0:
        return 0
    share = 100 * Fraction(str(part)) / Fraction(str(whole))
    return (share + Fraction(1, 2)) // 1


def _field(row, key, value=None):
    """A row's numeric field (or `value` when the field is one item of a list), with an
    error that names the field and the row. Negative numbers are rejected."""
    v = row.get(key) if value is None else value
    if v is None:
        raise ValueError("row %r is missing field %r" % (row.get("label"), key))
    try:
        if isinstance(v, bool):
            raise TypeError
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            "row %r: field %r must be a number, got %r" % (row.get("label"), key, v)
        ) from None
    if not math.isfinite(f) or f < 0:
        raise ValueError(
            "row %r: field %r must be a finite number, 0 or more, got %r"
            % (row.get("label"), key, v)
        )
    return v if isinstance(v, int) else f


def _is_light(color):
    """True for a light palette token or a hex colour whose luminance is 0.6 or more."""
    c = str(color)
    if c in LIGHT:
        return True
    if not re.fullmatch(r"#[0-9A-Fa-f]{3}|#[0-9A-Fa-f]{6}", c):
        return False
    h = c[1:]
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b >= 0.6


def _ink_class(color, dark=None):
    """Class for text on a fill: dark text on light fills, white otherwise."""
    if dark is None:
        dark = _is_light(color)
    return "in dk" if dark else "in"


def _color(c):
    c = str(c)
    if c in TOKENS:
        return "var(--%s)" % c
    if re.fullmatch(r"#[0-9A-Fa-f]{3}|#[0-9A-Fa-f]{6}", c):
        return c
    raise ValueError(
        "unknown colour %r: use a palette token (%s) or #rrggbb" % (c, " ".join(TOKENS))
    )


def _tone(t):
    if t in (None, ""):
        return ""
    if t not in TONES:
        raise ValueError("unknown tone %r: use one of %s" % (t, ", ".join(TONES)))
    return " " + t


def _rows(rows, keys):
    """Rows given as objects or as positional arrays, normalised to dicts."""
    if isinstance(rows, (str, bytes, dict)) or not hasattr(rows, "__iter__"):
        raise ValueError(
            "rows must be a list of objects or positional arrays, got %s"
            % type(rows).__name__
        )
    out = []
    for r in rows:
        if isinstance(r, dict):
            out.append({k: r.get(k) for k in keys})
        elif isinstance(r, (list, tuple)):
            out.append({k: (r[i] if i < len(r) else None) for i, k in enumerate(keys)})
        else:
            raise ValueError(
                "row %r must be an object or a positional array, not %s"
                % (r, type(r).__name__)
            )
    return out


def _cells(text):
    """Text width in average glyphs; M, W, … and East Asian wide characters count as two."""
    return sum(
        2 if ch in "MW…" or unicodedata.east_asian_width(ch) in "WF" else 1
        for ch in text
    )


def _wrap(text, max_chars, max_lines=2, measure=_cells):
    """Greedy word wrap into at most max_lines lines; over-long text is ellipsized."""
    max_chars = max(2, int(max_chars))

    def clip(line):
        if measure(line) <= max_chars:
            return line
        line = line[:max_chars]
        while line and measure(line + "…") > max_chars:
            line = line[:-1]
        return line.rstrip() + "…"

    lines, cur = [], ""
    for word in _s(text).split():
        cand = (cur + " " + word).strip()
        if measure(cand) <= max_chars or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        rest = " ".join(lines[max_lines - 1 :])
        lines = lines[: max_lines - 1] + [rest]
    return [clip(l) for l in lines] or [""]


def _text(x, yc, lines, cls, anchor, lh=14, base=BASE, style=""):
    """A <text> with one tspan per line, vertically centred on yc."""
    y0 = yc - (len(lines) - 1) * lh / 2 + base
    st = ' style="%s"' % style if style else ""
    spans = "".join(
        '<tspan x="%s" y="%s">%s</tspan>' % (_n(x), _n(y0 + i * lh), esc(l))
        for i, l in enumerate(lines)
    )
    return '<text class="%s" text-anchor="%s"%s>%s</text>' % (cls, anchor, st, spans)


def _label_width(text):
    """Width of 13px label text in viewBox units, rounded up for the widest sans fonts."""
    return sum(
        13
        if ch in "MWm@%ÆŒæœ" or ch > "\u024f"
        else 5.2
        if ch in "iljftI.,:;'|!/\\()[]-· "
        else 11
        if ch.isupper() or ch in "w#&+<=>^~"
        else 8.4
        for ch in text
    )


def _label_column(labels, cap=LABEL_CAP):
    """Width of the label column and each label's wrapped lines; never wider than cap."""
    lines = [_wrap(l, cap - 6, measure=_label_width) for l in labels]
    longest = max(_label_width(l) for ls in lines for l in ls)
    return min(cap, longest + 6), lines


def _svg(h, aria, body, cls="", width=W):
    c = ' class="%s"' % cls if cls else ""
    return '<svg%s viewBox="0 0 %s %s" role="img" aria-label="%s">%s</svg>' % (
        c,
        _n(width),
        _n(h),
        esc(aria),
        "".join(body),
    )


# ---- key figures ---------------------------------------------------------------------


def spark(values, color="accent", aria="Trend"):
    """A small trend bar: one bar per value, scaled to the largest."""
    if not isinstance(values, (list, tuple)):
        raise ValueError("spark values must be an array")
    vals = [_field({"label": aria}, "values", v) for v in values]
    if not vals:
        raise ValueError("spark needs at least one value")
    w, h, n = 120, 28, len(vals)
    gap = (
        0.0 if n == 1 else max(0.0, min(2.0, (w - n) / (n - 1)))
    )  # the gap shrinks to 0 before the bars
    mx = max(vals) or 1
    bw = max(
        0.0, (w - gap * (n - 1)) / n
    )  # below 1 unit once there are more than 120 values
    fill = _color(color)
    bars = []
    for i, v in enumerate(vals):
        bh = max(0.5, h * (v / mx)) if v > 0 else 0.0
        bars.append(
            '<rect x="%s" y="%s" width="%s" height="%s" rx="1" style="fill:%s"><title>%s</title></rect>'
            % (
                format(i * (bw + gap), ".12g"),
                _n(h - bh),
                format(bw, ".12g"),
                _n(bh),
                fill,
                esc(_num(v)),
            )
        )
    return (
        '<svg class="spark" viewBox="0 0 %d %d" role="img" aria-label="%s">%s</svg>'
        % (w, h, esc(aria), "".join(bars))
    )


def tiles(items):
    """Boxed key figures, four at most; a tile with `trend` gets a trend bar."""
    out = ['<div class="tiles">']
    for it in _rows(items, ["value", "label", "note", "tone", "trend", "trend_color"]):
        if it["value"] is None or it["value"] == "":
            raise ValueError("tile %r is missing field 'value'" % _s(it["label"]))
        parts = [
            '<div class="tile%s"><div class="v">%s</div><div class="l">%s</div>'
            % (_tone(it["tone"]), esc(it["value"]), esc(it["label"]))
        ]
        if it["trend"]:
            col = it["trend_color"] or (it["tone"] or "accent")
            parts.append(spark(it["trend"], col, "Trend of " + _s(it["label"])))
        if it["note"]:
            parts.append('<div class="s">%s</div>' % esc(it["note"]))
        parts.append("</div>")
        out.append("".join(parts))
    out.append("</div>")
    return "\n".join(out)


def stat_row(items):
    """Key figures without boxes: one hairline-ruled row."""
    rows = _rows(items, ["value", "label", "tone"])
    for it in rows:
        if it["value"] is None or it["value"] == "":
            raise ValueError("stat %r is missing field 'value'" % _s(it["label"]))
    cells = "".join(
        '<div><div class="v%s">%s</div><div class="l">%s</div></div>'
        % (_tone(it["tone"]), esc(it["value"]), esc(it["label"]))
        for it in rows
    )
    return '<div class="statrow">%s</div>' % cells


def facts_strip(items):
    """A one-line strip of label/value facts; restrained alternative to tiles."""
    return '<div class="facts">%s</div>' % "".join(
        "<span><b>%s</b> %s</span>" % (esc(it["label"]), esc(it["value"]))
        for it in _rows(items, ["label", "value"])
    )


# ---- charts --------------------------------------------------------------------------


def _value_rows(name, rows, total, unit):
    """The row layout hbar and dot_plot share: checked values, the label column, value
    and share texts, the width those need, the scale maximum and tooltips."""
    rs = _rows(rows, ["label", "value", "color"])
    if not rs:
        raise ValueError("%s needs at least one row" % name)
    if total is not None:
        try:
            if isinstance(total, bool):
                raise TypeError
            checked_total = float(total)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("total must be a number, got %r" % (total,)) from None
        if not (math.isfinite(checked_total) and checked_total > 0):
            raise ValueError("total must be a finite positive number")
        if not isinstance(total, int):
            total = checked_total
    for r in rs:
        r["value"] = _field(r, "value")
    lab_w, lines = _label_column([r["label"] for r in rs])
    for r, ls in zip(rs, lines, strict=True):
        r["lines"] = ls
        r["val"] = "%s%s" % (_num(r["value"]), unit)
        r["share"] = " · %d %%" % _pct(r["value"], total) if total is not None else ""
        r["tip"] = "%s: %s%s" % (_s(r["label"]), r["val"], r["share"])
    # The unit is never wrapped, and a bold W can be wider than its 13px em.
    unit_w = len(str(unit)) * 15
    right = (
        max(len(_num(r["value"])) * LAB_CH + len(r["share"]) * CAP_CH for r in rs)
        + unit_w
        + 14
    )
    mx = max(r["value"] for r in rs)
    return rs, lab_w, right, (mx if mx > 0 else 1), all(len(ls) == 1 for ls in lines)


def _row_texts(r, lab_w, x, yc):
    """A row's label, right-aligned in the label column, and its value text at x."""
    pc = '<tspan class="pc">%s</tspan>' % esc(r["share"]) if r["share"] else ""
    return _text(
        lab_w, yc, r["lines"], "lab", "end"
    ) + '<text x="%s" y="%s" class="val">%s%s</text>' % (
        _n(x),
        _n(yc + BASE),
        esc(r["val"]),
        pc,
    )


def hbar(rows, aria, total=None, unit="", color="accent"):
    """Horizontal bars with count (and share of `total`); per-row colour optional."""
    rs, lab_w, right, mx, single = _value_rows("hbar", rows, total, unit)
    x0 = lab_w + 8
    width = max(W, x0 + right + 40)
    avail = width - x0 - right
    bar_h = 20
    pitch = 30 if single else 36
    body = []
    for i, r in enumerate(rs):
        y = 6 + i * pitch
        w = avail * (r["value"] / mx)
        body.append(
            '<rect x="%s" y="%s" width="%s" height="%s" rx="3" style="fill:%s"><title>%s</title></rect>'
            % (_n(x0), _n(y), _n(w), bar_h, _color(r["color"] or color), esc(r["tip"]))
        )
        body.append(_row_texts(r, lab_w, x0 + w + 6, y + bar_h / 2))
    return _svg(6 + len(rs) * pitch - (pitch - bar_h) + 6, aria, body, width=width)


def dot_plot(rows, aria, total=None, unit="", color="accent"):
    """A dot on a thin stem per row; lighter than bars for many rows or close values."""
    rs, lab_w, right, mx, single = _value_rows("dot_plot", rows, total, unit)
    x0 = lab_w + 14
    width = max(W, x0 + right + 48)
    avail = width - x0 - right - 8
    pitch = 26 if single else 34
    body = []
    for i, r in enumerate(rs):
        yc = 14 + i * pitch
        x = x0 + avail * (r["value"] / mx)
        body.append(
            '<line x1="%s" y1="%s" x2="%s" y2="%s" style="stroke:var(--line);stroke-width:3"/>'
            % (_n(x0), _n(yc), _n(x), _n(yc))
        )
        body.append(
            '<circle cx="%s" cy="%s" r="7" style="fill:%s"><title>%s</title></circle>'
            % (_n(x), _n(yc), _color(r["color"] or color), esc(r["tip"]))
        )
        body.append(_row_texts(r, lab_w, x + 12, yc))
    return _svg(14 + (len(rs) - 1) * pitch + 14, aria, body, width=width)


def stacked(rows, segments, aria, n_label="n"):
    """100 % stacked bars, counts inside each segment, n at the end of the row."""
    rs = _rows(rows, ["label", "values"])
    segs = _rows(segments, ["name", "color", "dark"])
    if not rs or not segs:
        raise ValueError("stacked needs rows and segments")
    for r in rs:
        if not isinstance(r["values"], (list, tuple)):
            raise ValueError(
                "row %r is missing field 'values' (one number per segment)" % r["label"]
            )
        if len(r["values"]) != len(segs):
            raise ValueError(
                "row %r has %d values for %d segments"
                % (r["label"], len(r["values"]), len(segs))
            )
        r["values"] = [_field(r, "values", v) for v in r["values"]]
    lab_w, lines = _label_column([r["label"] for r in rs])
    totals = []
    for r in rs:
        total = sum(r["values"])
        if not math.isfinite(total):
            raise ValueError("row %r: total must be finite" % r["label"])
        totals.append(total)
    # Reserve room for wide glyphs in the caller's label and in the total.
    n_w = len(str(n_label)) * 12 + max(len(_num(t)) for t in totals) * 8 + 22
    x0 = lab_w + 8
    chart_w = max(W, x0 + n_w + 40)
    avail = chart_w - x0 - n_w
    bar_h = 28
    pitch = 38 if all(len(l) == 1 for l in lines) else 42
    body = []
    descriptions = []
    for i, r in enumerate(rs):
        y = 6 + i * pitch
        yc = y + bar_h / 2
        tot = totals[i] or 1
        body.append(_text(lab_w, yc, lines[i], "lab", "end"))
        x = x0
        row_tips = []
        for s, v in zip(segs, r["values"], strict=True):
            if v <= 0:
                continue
            w = avail * (v / tot)
            tip = "%s · %s: %s of %s (%d %%)" % (
                _s(r["label"]),
                _s(s["name"]),
                _num(v),
                _num(totals[i]),
                _pct(v, tot),
            )
            row_tips.append(tip)
            body.append(
                '<rect x="%s" y="%s" width="%s" height="%s" rx="2" style="fill:%s"><title>%s</title></rect>'
                % (
                    format(x, ".12g"),
                    _n(y),
                    format(w, ".12g"),
                    bar_h,
                    _color(s["color"]),
                    esc(tip),
                )
            )
            if w >= len(_num(v)) * 8 + 6:
                body.append(
                    '<text x="%s" y="%s" text-anchor="middle" class="%s">%s</text>'
                    % (
                        _n(x + w / 2),
                        _n(yc + BASE),
                        _ink_class(s["color"], s["dark"]),
                        esc(_num(v)),
                    )
                )
            x += w
        descriptions.extend(row_tips)
        title = "<title>%s</title>" % esc("; ".join(row_tips)) if row_tips else ""
        body.append(
            '<text x="%s" y="%s" class="pc">%s%s</text>'
            % (
                _n(x0 + avail + 8),
                _n(yc + BASE),
                esc("%s=%s" % (n_label, _num(totals[i]))),
                title,
            )
        )
    if descriptions:
        body.insert(0, "<desc>%s</desc>" % esc("; ".join(descriptions)))
    return _svg(6 + len(rs) * pitch - (pitch - bar_h) + 6, aria, body, width=chart_w)


def legend(items):
    """Colour key for a figure's series or actors."""
    return '<div class="legend">%s</div>' % "".join(
        '<span><i style="background:%s"></i>%s</span>'
        % (_color(it["color"]), esc(it["name"]))
        for it in _rows(items, ["name", "color"])
    )


_legend = legend  # figure() takes a `legend` argument that shadows the function


# ---- process strips ------------------------------------------------------------------


def _actors(steps, actors):
    """Actor order (given first, then by first appearance) and each actor's colour."""
    if actors is not None and not isinstance(actors, dict):
        raise ValueError("actors must be an object {name: colour}")
    order = list(actors or {})
    for s in steps:
        if s["actor"] not in order:
            order.append(s["actor"])
    cols = {a: c for a, c in (actors or {}).items() if c is not None}
    for i, a in enumerate(order):
        if a not in cols:
            # A default another actor already has gives way to an unused colour.
            c = ACTOR_COLOURS[i % len(ACTOR_COLOURS)]
            taken = {str(used) for used in cols.values()}
            free = [f for f in ACTOR_COLOURS if f not in taken]
            cols[a] = free[0] if c in taken and free else c
    return order, cols


def _rail_pad(st, primary, n):
    """Rail end inset: wide enough that the first and last captions and actor tags stay
    inside the viewBox, at most the inset that gives every step an equal column."""
    widest = max(26.0, W / (2 * n))
    need = 0.0
    for s in (st[0], st[-1]):
        lines = _wrap(s["label"], (2 * widest - 4) // CAP_CH)
        if s["actor"] != primary:
            lines += _wrap(s["actor"], (2 * widest - 2) // CAP_CH, 1)
        need = max(need, max(_cells(l) for l in lines) * CAP_CH / 2)
    return min(
        widest, max(26.0, need + 2.5)
    )  # 2 for the wrap margin, .5 against float floor


def process_strip(steps, variant="chevron", aria="Process", actors=None):
    """Numbered steps coloured by who acts: chevron flow, timeline rail or HTML card lane."""
    st = _rows(steps, ["label", "actor"])
    if not st:
        raise ValueError("process_strip needs at least one step")
    for s in st:
        s["actor"] = _s(s["actor"])
    order, cols = _actors(st, actors)
    primary = order[0]
    n = len(st)
    if variant == "cards":
        cards = []
        for i, s in enumerate(st):
            cards.append(
                '<div role="listitem" class="st" style="border-top-color:%s"><div class="n">%d</div><div class="t">%s</div><div class="w">%s</div></div>'
                % (_color(cols[s["actor"]]), i + 1, esc(s["label"]), esc(s["actor"]))
            )
        return '<div class="lane" role="list" aria-label="%s">%s</div>' % (
            esc(aria),
            "".join(cards),
        )
    if variant == "chevron":
        # Leave space for a few caption characters under every step.
        chart_w = max(W, n * 32)
        bw = chart_w / n
        cap = [_wrap(s["label"], (bw - 4) // CAP_CH) for s in st]
        h_box = 36
        body = []
        for i, s in enumerate(st):
            x = i * bw
            tip = min(8.0, bw / 4)
            pts = [
                (x, 4),
                (x + bw - tip, 4),
                (x + bw, 4 + h_box / 2),
                (x + bw - tip, 4 + h_box),
                (x, 4 + h_box),
                (x + tip if i else x, 4 + h_box / 2),
            ]
            body.append(
                '<polygon points="%s" style="fill:%s"><title>%d. %s · %s</title></polygon>'
                % (
                    " ".join("%s,%s" % (_n(a), _n(b)) for a, b in pts),
                    _color(cols[s["actor"]]),
                    i + 1,
                    esc(s["label"]),
                    esc(s["actor"]),
                )
            )
            body.append(
                '<text x="%s" y="%s" text-anchor="middle" class="%s">%d</text>'
                % (
                    _n(x + bw / 2),
                    _n(4 + h_box / 2 + BASE),
                    _ink_class(cols[s["actor"]]),
                    i + 1,
                )
            )
            body.append(
                _text(
                    x + bw / 2,
                    4 + h_box + 16 + (len(cap[i]) - 1) * 6.5,
                    cap[i],
                    "cap",
                    "middle",
                    lh=13,
                    base=0,
                )
            )
        h = 4 + h_box + 16 + max(len(c) for c in cap) * 13 + 2
        svg = _svg(h, aria, body, width=chart_w)
        if len(order) > 1:
            svg += legend([{"name": a, "color": cols[a]} for a in order])
        return svg
    if variant == "rail":
        pad = _rail_pad(st, primary, n) if n > 1 else W / 2
        # Leave space for the 27-unit outlined marker plus a gap.
        chart_w = max(W, 2 * pad + (n - 1) * 32)
        dx = (chart_w - 2 * pad) / (n - 1) if n > 1 else 0
        cy = TAG_Y + 21
        body = [
            '<line x1="%s" y1="%d" x2="%s" y2="%d" style="stroke:var(--line);stroke-width:3"/>'
            % (_n(pad), cy, _n(chart_w - pad), cy)
        ]
        caps = []
        for i, s in enumerate(st):
            x = pad + i * dx
            room = (
                chart_w if n == 1 else (min(2 * pad, dx) if i in (0, n - 1) else dx)
            )  # text width centred on x
            cap = _wrap(s["label"], (room - 4) // CAP_CH)
            caps.append(cap)
            col = _color(cols[s["actor"]])
            title = "<title>%d. %s · %s</title>" % (
                i + 1,
                esc(s["label"]),
                esc(s["actor"]),
            )
            if s["actor"] == primary:
                body.append(
                    '<circle cx="%s" cy="%d" r="13" style="fill:%s">%s</circle>'
                    % (_n(x), cy, col, title)
                )
                body.append(
                    '<text x="%s" y="%s" text-anchor="middle" class="%s">%d</text>'
                    % (_n(x), _n(cy + BASE), _ink_class(cols[s["actor"]]), i + 1)
                )
            else:
                body.append(
                    '<circle cx="%s" cy="%d" r="12" style="fill:var(--bg);stroke:%s;stroke-width:3">%s</circle>'
                    % (_n(x), cy, col, title)
                )
                body.append(
                    '<text x="%s" y="%s" text-anchor="middle" class="in" style="fill:%s">%d</text>'
                    % (_n(x), _n(cy + BASE), col, i + 1)
                )
                tag = _wrap(s["actor"], (room - 2) // CAP_CH, 1)
                body.append(
                    _text(
                        x, TAG_Y, tag, "cap hd", "middle", base=0, style="fill:%s" % col
                    )
                )
            body.append(
                _text(
                    x,
                    cy + 30 + (len(cap) - 1) * 6.5,
                    cap,
                    "cap",
                    "middle",
                    lh=13,
                    base=0,
                )
            )
        h = cy + 30 + max(len(c) for c in caps) * 13 + 2
        return _svg(h, aria, body, width=chart_w)
    raise ValueError(
        "unknown process_strip variant %r: use chevron, rail or cards" % variant
    )


# ---- ordinal scales ------------------------------------------------------------------


def _chip(name, color, bare=False, item=False):
    role = ' role="listitem"' if item else ""
    return '<span class="chip%s"%s><i style="background:%s"></i>%s</span>' % (
        " bare" if bare else "",
        role,
        _color(color),
        esc(name),
    )


def _chip_group(levels, label=None):
    chips = "".join(_chip(level["name"], level["color"], item=True) for level in levels)
    heading = '<div class="gh">%s</div>' % esc(label) if label is not None else ""
    return '<div class="g">%s<div class="chips" role="list">%s</div></div>' % (
        heading,
        chips,
    )


def ordinal_scale(levels, variant="ladder", aria="Scale", groups=None, columns=None):
    """Ordered levels (severity, maturity): rising ladder, grouped chips, rule table or blocks.

    groups: [{label, from, to}] with inclusive level indices, drawn as brackets (ladder)
    or chip groups (chips). Table rows come from each level's `cells`, headed by `columns`.
    """
    lv = _rows(levels, ["name", "color", "cells"])
    if not lv:
        raise ValueError("ordinal_scale needs at least one level")
    gs = _rows(groups or [], ["label", "from", "to"])
    for g in gs:
        for k in ("from", "to"):
            v = g[k]
            if (
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(v)
                or v != int(v)
            ):
                raise ValueError(
                    "group %r: %r must be a whole level index, got %r"
                    % (g["label"], k, v)
                )
            g[k] = int(v)
        if not (0 <= g["from"] <= g["to"] < len(lv)):
            raise ValueError(
                "group %r: from/to must be level indices 0 to %d, from <= to"
                % (g["label"], len(lv) - 1)
            )
    n = len(lv)
    if variant == "table":
        for level in lv:
            cells = level["cells"]
            if cells is not None and not isinstance(cells, (list, tuple)):
                raise ValueError("level %r: cells must be an array" % level["name"])
        if columns is not None and not isinstance(columns, (list, tuple)):
            raise ValueError("columns must be an array")
        ncells = max(len(l["cells"] or []) for l in lv)
        cols = list(columns) if columns else ["Level"] + ["Detail"] * ncells
        if len(cols) != 1 + ncells:
            raise ValueError(
                "columns needs %d names (level + %d cells)" % (1 + ncells, ncells)
            )
        head = "".join("<th>%s</th>" % esc(c) for c in cols)
        body = "".join(
            "<tr><td>%s</td>%s</tr>"
            % (
                _chip(l["name"], l["color"], True),
                "".join(
                    "<td>%s</td>" % esc(c)
                    for c in (list(l["cells"] or []) + [""] * ncells)[:ncells]
                ),
            )
            for l in lv
        )
        return (
            '<div class="scroll"><table class="rule" aria-label="%s"><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>'
            % (esc(aria), head, body)
        )
    if variant == "chips":
        if not gs:
            return '<div class="chips" role="list" aria-label="%s">%s</div>' % (
                esc(aria),
                "".join(_chip(l["name"], l["color"], item=True) for l in lv),
            )
        boundaries = {0, n}
        for g in gs:
            boundaries.update((g["from"], g["to"] + 1))
        cuts = sorted(boundaries)
        out = []
        for first, last in itertools.pairwise(cuts):
            labels = [_s(g["label"]) for g in gs if g["from"] <= first <= g["to"]]
            out.append(
                _chip_group(lv[first:last], " · ".join(labels) if labels else None)
            )
        return '<div class="groups" role="group" aria-label="%s">%s</div>' % (
            esc(aria),
            "".join(out),
        )
    gap = 3
    chart_w = max(W, gap * (n - 1) + n)
    bw = (chart_w - gap * (n - 1)) / n
    if variant == "blocks":
        body = []
        for i, l in enumerate(lv):
            x = i * (bw + gap)
            name = _wrap(l["name"], (bw - 6) // LAB_CH, 1)
            body.append(
                '<rect x="%s" y="3" width="%s" height="30" rx="3" style="fill:%s"><title>%s</title></rect>'
                % (_n(x), _n(bw), _color(l["color"]), esc(l["name"]))
            )
            body.append(_text(x + bw / 2, 18, name, _ink_class(l["color"]), "middle"))
        return _svg(36, aria, body, width=chart_w)
    if variant == "ladder":
        top = 0
        body = []
        if gs:
            lane_ends = []
            for g in sorted(gs, key=lambda group: group["from"]):
                lane = next(
                    (i for i, end in enumerate(lane_ends) if end < g["from"]),
                    len(lane_ends),
                )
                if lane == len(lane_ends):
                    lane_ends.append(g["to"])
                else:
                    lane_ends[lane] = g["to"]
                y = TAG_Y + lane * 20
                x1 = int(g["from"]) * (bw + gap)
                x2 = (int(g["to"]) + 1) * (bw + gap) - gap
                lab = _wrap(g["label"], (x2 - x1) // CAP_CH, 1)
                body.append(
                    '<line x1="%s" y1="%d" x2="%s" y2="%d" style="stroke:var(--dim);stroke-width:1.5"/>'
                    % (_n(x1 + 2), y + 8, _n(x2 - 2), y + 8)
                )
                body.append(_text((x1 + x2) / 2, y, lab, "cap", "middle", base=0))
            top = TAG_Y + (len(lane_ends) - 1) * 20 + 13
        step = 30 / max(1, n - 1)
        names = [_wrap(l["name"], (bw - 2) // LAB_CH) for l in lv]
        for i, l in enumerate(lv):
            x = i * (bw + gap)
            bh = 14 + i * step
            body.append(
                '<rect x="%s" y="%s" width="%s" height="%s" rx="3" style="fill:%s"><title>%d. %s</title></rect>'
                % (
                    _n(x),
                    _n(top + 44 - bh + 2),
                    _n(bw),
                    _n(bh),
                    _color(l["color"]),
                    i + 1,
                    esc(l["name"]),
                )
            )
            body.append(
                _text(
                    x + bw / 2,
                    top + 62 + (len(names[i]) - 1) * 7,
                    names[i],
                    "lab",
                    "middle",
                    base=0,
                )
            )
        return _svg(
            top + 62 + max(len(nm) for nm in names) * 14, aria, body, width=chart_w
        )
    raise ValueError(
        "unknown ordinal_scale variant %r: use ladder, chips, table or blocks" % variant
    )


# ---- prose components ----------------------------------------------------------------


def figure(svg, footnote=None, legend=None):
    """Wrap a figure with an optional legend and the footnote (n, method, caveat) under it.

    `svg` is markup, normally another component's output, and is not escaped.
    `legend` is a list of {name, color}.
    """
    parts = ['<figure class="fig">', str(svg)]
    if legend:
        parts.append(_legend(legend))
    if footnote:
        parts.append('<figcaption class="fn">%s</figcaption>' % esc(footnote))
    parts.append("</figure>")
    return "".join(parts)


def blockquote(text, cite=None):
    c = "<cite>%s</cite>" % esc(cite) if cite else ""
    return "<blockquote><p>%s</p>%s</blockquote>" % (esc(text), c)


def box(text, variant=None, title=None):
    if variant not in (None, "") and variant not in BOXES:
        raise ValueError(
            "unknown box variant %r: use one of %s" % (variant, ", ".join(BOXES))
        )
    t = '<b class="t">%s</b> ' % esc(title) if title else ""
    return '<div class="box%s">%s%s</div>' % (
        " " + variant if variant else "",
        t,
        esc(text),
    )


def chapter_bar(chapters, current=0):
    """Sticky chapter navigation for a linear report; `current` is highlighted."""
    links = []
    for i, c in enumerate(_rows(chapters, ["label", "href"])):
        href = str(c["href"] or "")
        href = href if href.startswith("#") else "#" + href
        links.append(
            '<a href="%s"%s>%s</a>'
            % (esc(href), ' class="on"' if i == int(current) else "", esc(c["label"]))
        )
    return '<nav class="chapters" aria-label="Chapters">%s</nav>' % "".join(links)


def numbered_heading(number, title, id=None, level=2, prefix="Section"):
    lv = int(level)
    if lv not in (2, 3) or (not isinstance(level, str) and level != lv):
        raise ValueError("level must be 2 or 3")
    num = "%02d" % number if isinstance(number, int) else str(number)
    ida = ' id="%s"' % esc(id) if id else ""
    return (
        '<h%d class="secnum"%s><span class="n">%s</span><span class="t">%s</span></h%d>'
        % (lv, ida, esc(("%s %s" % (prefix, num)).strip()), esc(title), lv)
    )


COMPONENTS = {
    f.__name__: f
    for f in (
        tiles,
        stat_row,
        facts_strip,
        hbar,
        dot_plot,
        stacked,
        spark,
        process_strip,
        ordinal_scale,
        legend,
        figure,
        blockquote,
        box,
        chapter_bar,
        numbered_heading,
    )
}


# ---- demo page -----------------------------------------------------------------------


def _read(*parts):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), *parts)
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _css():
    return _read("..", "references", "components.css")


def _palette():
    """The plugin's default palette, theme/palette.css at the plugin root."""
    return _read("..", "..", "..", "theme", "palette.css")


def demo():
    """A self-contained page that exercises every component and variant."""
    steps = [
        ("Request", "Person"),
        ("Plan", "Agent"),
        ("Build and validate", "Agent"),
        ("Self-review", "Agent"),
        ("Open merge request", "Agent"),
        ("Review loop", "Agent"),
        ("Approve and merge", "Person"),
        ("Release and watch", "Agent"),
    ]
    levels = [
        {"name": "trivial", "color": "dim", "cells": ["cosmetic", "fixed silently"]},
        {"name": "minor", "color": "s1", "cells": ["maintenance", "fixed silently"]},
        {
            "name": "moderate",
            "color": "s2",
            "cells": ["debatable", "fixed if the pattern is clear"],
        },
        {"name": "major", "color": "accent", "cells": ["real bug", "targeted fix"]},
        {"name": "severe", "color": "warn", "cells": ["serious flaw", "escalated"]},
        {"name": "critical", "color": "crit", "cells": ["stop-ship", "escalated"]},
    ]
    groups = [
        {"label": "fixed silently", "from": 0, "to": 1},
        {"label": "fixed if clear", "from": 2, "to": 2},
        {"label": "targeted fix", "from": 3, "to": 3},
        {"label": "escalated", "from": 4, "to": 5},
    ]
    usage_rows = [
        ("Daily", 20),
        ("A few times a week", 12, "s2"),
        ("Rarely", 6, "dim"),
        ("Never", 2, "dim"),
        (
            "A deliberately long answer label that must wrap and then ellipsize instead of overflowing",
            2,
            "warn",
        ),
    ]
    segs = [
        {"name": "under 1 h", "color": "s1"},
        {"name": "1 to 3 h", "color": "s2"},
        {"name": "over 3 h", "color": "accent"},
        {"name": "unsure", "color": "dim"},
    ]
    b = []
    a = b.append
    a(
        chapter_bar(
            [
                ("Figures", "figures"),
                ("Charts", "charts"),
                ("Process", "process"),
                ("Scales", "scales"),
                ("Prose", "prose"),
            ]
        )
    )
    a(numbered_heading(1, "Key figures", "figures"))
    a(
        tiles(
            [
                {"value": "50 %", "label": "use it daily", "note": "20 of 40 answers"},
                {
                    "value": "30 %",
                    "label": "weekly",
                    "note": "12 of 40",
                    "tone": "warn",
                },
                {
                    "value": "412",
                    "label": "requests, last month",
                    "trend": [120, 180, 260, 310, 290, 412],
                    "note": "six months",
                },
                {
                    "value": "3",
                    "label": "incidents",
                    "tone": "crit",
                    "trend": [5, 4, 4, 2, 3, 3],
                },
            ]
        )
    )
    a(
        stat_row(
            [
                {"value": "50 %", "label": "daily use"},
                {"value": "12", "label": "teams", "tone": "ok"},
                {"value": "4.2 h", "label": "median weekly time", "tone": "warn"},
                {"value": "3", "label": "incidents", "tone": "crit"},
            ]
        )
    )
    a(
        facts_strip(
            [
                ("Answers", "40"),
                ("Period", "6 months"),
                ("Teams", "12"),
                ("Method", "anonymous form"),
            ]
        )
    )
    a(numbered_heading(2, "Charts", "charts"))
    a(
        figure(
            hbar(usage_rows, "How often people use the tool", total=40),
            "n=40, single choice. Invented demo data.",
            [
                {"name": "regular", "color": "accent"},
                {"name": "occasional", "color": "s2"},
                {"name": "rare", "color": "dim"},
            ],
        )
    )
    a(
        figure(
            dot_plot(
                [
                    ("Team A", 20),
                    ("Team B", 15),
                    ("Team C", 12),
                    ("Team D", 9),
                    ("Team E", 4),
                ],
                "Users per team",
                unit=" users",
            ),
            "Dot plot of the same kind of count.",
        )
    )
    a(
        figure(
            stacked(
                [
                    ("All", [8, 10, 18, 4]),
                    ("Group A", [5, 6, 12, 2]),
                    ("Group B", [3, 4, 6, 2]),
                ],
                segs,
                "Weekly time by group",
            ),
            "100 % stacked; counts inside, n at the end.",
            [{"name": s["name"], "color": s["color"]} for s in segs],
        )
    )
    a(numbered_heading(3, "Process strips", "process"))
    for i, v in enumerate(("chevron", "rail", "cards"), 1):
        a(numbered_heading("3.%d" % i, "Variant: " + v, level=3, prefix=""))
        a(
            figure(
                process_strip(steps, v, "Delivery flow, " + v), "Who acts at each step."
            )
        )
    a(numbered_heading(4, "Ordinal scales", "scales"))
    for i, v in enumerate(("ladder", "chips", "table", "blocks"), 1):
        a(numbered_heading("4.%d" % i, "Variant: " + v, level=3, prefix=""))
        a(
            figure(
                ordinal_scale(
                    levels,
                    v,
                    "Severity bands, " + v,
                    groups=groups,
                    columns=["Band", "Means", "Handling"],
                )
            )
        )
    a(numbered_heading(5, "Prose components", "prose"))
    a(
        blockquote(
            'A quote from a free-text answer, with <markup> & quotes "escaped".',
            "Respondent, team B",
        )
    )
    for v in BOXES:
        a(box("Box variant %s." % v, v, v.capitalize()))
    a(box("Plain box, no variant."))
    a(
        legend(
            [
                {"name": n, "color": c}
                for n, c in (
                    ("accent", "accent"),
                    ("s1", "s1"),
                    ("s2", "s2"),
                    ("ok", "ok"),
                    ("warn", "warn"),
                    ("crit", "crit"),
                )
            ]
        )
    )
    a(
        '<div class="scroll"><table class="rule"><thead><tr><th>Month</th><th class="num">Requests</th><th class="num">Share</th></tr></thead>'
        '<tbody><tr><td>May</td><td class="num">310</td><td class="num">43 %</td></tr><tr><td>June</td><td class="num">412</td><td class="num">57 %</td></tr></tbody></table></div>'
    )
    a(
        '<p><span class="tag ok">ok</span><span class="tag warn">warn</span><span class="tag crit">crit</span><span class="tag new">new</span> <span class="pill">pill</span></p>'
    )
    page = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>Report Components</title>",
        "<style>",
        "/* palette.css start */",
        _palette().rstrip("\n"),
        "/* palette.css end */",
        "/* components.css start */",
        _css().rstrip("\n"),
        "/* components.css end */",
        "*{box-sizing:border-box}",
        "body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 var(--sans)}",
        "main{max-width:960px;margin:0 auto;padding:16px 16px 80px}",
        "h1{color:var(--ink);font-size:26px;margin:16px 0 4px}",
        "table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:6px 9px;text-align:left;vertical-align:top}",
        ".scroll{overflow-x:auto}",
        "</style>",
        "</head>",
        "<body>",
        "<main>",
        "<h1>Report components</h1>",
        "<p>Every component from report_components.py, rendered with references/components.css.</p>",
        "\n".join(b),
        "</main>",
        "</body>",
        "</html>",
    ]
    return "\n".join(page) + "\n"


# ---- command line --------------------------------------------------------------------


def _write(text):
    """Write to stdout as UTF-8 whatever the locale's encoding is; a closed pipe is fine."""
    buf = getattr(sys.stdout, "buffer", None)
    if buf is None:  # stdout swapped for a text stream, e.g. in a test
        sys.stdout.write(text)
        return
    data = text.encode("utf-8")
    try:
        sys.stdout.flush()
        buf.write(data)
        buf.flush()
    except BrokenPipeError:
        # Python flushes the unwritten rest again at exit, so give it somewhere to go.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


def _open_regular(path, flags):
    fd = os.open(path, flags | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("%s must be a regular file" % path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def main(argv):
    if not argv:
        usage(sys.stderr)
        return 2
    if argv[0] in ("-h", "--help"):
        usage()
        return 0
    if argv[0] == "--demo":
        _write(demo())
        return 0
    name, rest = argv[0], argv[1:]
    if rest and rest[0] in ("-h", "--help"):
        usage()
        return 0
    if name not in COMPONENTS:
        sys.stderr.write(
            "report_components.py: unknown component %r; components: %s\n"
            % (name, ", ".join(COMPONENTS))
        )
        return 2
    if len(rest) != 2 or rest[0] not in ("--json", "--json-file"):
        sys.stderr.write(
            "report_components.py: %s needs --json 'ARGS' or --json-file PATH\n" % name
        )
        usage(sys.stderr)
        return 2
    try:
        if rest[0] == "--json":
            args = json.loads(rest[1])
        else:
            with open(rest[1], encoding="utf-8", opener=_open_regular) as fh:
                args = json.load(fh)
        if not isinstance(args, (list, dict)):
            raise ValueError(
                "ARGS must be a JSON object or array, got %s" % type(args).__name__
            )
        out = (
            COMPONENTS[name](*args)
            if isinstance(args, list)
            else COMPONENTS[name](**args)
        )
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OverflowError,
        RecursionError,
    ) as exc:
        sys.stderr.write(
            "report_components.py %s: %s\nrun with --help for argument shapes\n"
            % (name, exc)
        )
        return 2
    try:
        _write(out + "\n")
    except UnicodeEncodeError:
        sys.stderr.write(
            "report_components.py %s: output contains invalid Unicode\n" % name
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
