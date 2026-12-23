#!/usr/bin/env bash
# Renders report_components.py --demo from the stylized-report and structured-report copies and
# checks each page is self-contained (no external script, stylesheet or URL), has balanced tags and
# escapes text; then runs the command line of each copy against argument and data errors.
set -euo pipefail

dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
plugin="$(cd "$dir/../../html-report" && pwd)"
skills="$plugin/skills"

if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'; then
  echo "FAIL python3 3.8+ is required"; exit 1
fi

status=0
fail() { printf 'FAIL %s\n' "$*"; status=1; }

# expect NAME WANT_EXIT CHECK ARGS...: runs the script, checks the exit code, and pipes stdout and
# stderr together into the Python CHECK (reads the text from stdin, prints a problem or nothing).
# expect_stdout is the same on stdout alone.
expect() { _expect both "$@"; }
expect_stdout() { _expect stdout "$@"; }
_expect() {
  local streams="$1" name="$2" want="$3" check="$4"; shift 4
  local out rc=0
  if [[ "$streams" == both ]]; then out="$(python3 "$script" "$@" 2>&1)" || rc=$?
  else out="$(python3 "$script" "$@" 2>/dev/null)" || rc=$?; fi
  if [[ "$rc" != "$want" ]]; then fail "$copy_name $name: exit $rc, want $want"; return; fi
  local problem
  problem="$(printf '%s' "$out" | python3 -c "$check")" || problem="check crashed"
  if [[ -n "$problem" ]]; then fail "$copy_name $name: $problem"; else echo "PASS $copy_name $name"; fi
}
# has NEEDLE: a CHECK that wants the Python string literal NEEDLE in the output.
has() { printf 'import sys; n = %s; print("" if n in sys.stdin.read() else "missing " + n)' "$1"; }

for copy in "$skills/stylized-report" "$skills/structured-report"; do
  copy_name="${copy##*/}"
  script="$copy/scripts/report_components.py"
  if ! out="$(python3 "$script" --demo)"; then
    fail "$copy_name: --demo exited non-zero"; continue
  fi
  if problems="$(printf '%s' "$out" | python3 -c '
import re, sys
page = sys.stdin.read()
bad = []
for needle in ("<script src", "<link", "http://", "https://"):
    if needle in page:
        bad.append("contains %r" % needle)
for tag in ("svg", "div", "table", "section", "figure"):
    opens = len(re.findall(r"<%s[\s>]" % tag, page))
    closes = len(re.findall(r"</%s>" % tag, page))
    if opens != closes:
        bad.append("<%s> opens %d times, closes %d" % (tag, opens, closes))
if re.search(r"\b(?:x|cx|x1|x2)=\"-", page):
    bad.append("an x coordinate is negative")
for needle in ("&lt;markup&gt;", "&quot;escaped&quot;"):
    if needle not in page:
        bad.append("escaped text %r missing" % needle)
if "<markup>" in page:
    bad.append("raw <markup> was not escaped")
print("\n".join(bad))
')" && [[ -z "$problems" ]]; then
    echo "PASS $copy_name: demo is self-contained, balanced and escaped"
  else
    printf 'FAIL %s:\n%s\n' "$copy_name" "$problems"; status=1
  fi

  usage_line='import sys; print("" if any(l.startswith("Usage:") for l in sys.stdin.read().splitlines()) else "no Usage: line")'
  expect "no args exits 2 with usage" 2 "$usage_line"
  expect_stdout "-h prints usage on stdout" 0 "$usage_line" -h
  expect_stdout "--help after a component prints usage" 0 "$usage_line" hbar --help
  expect "unknown component is named" 2 "$(has '"unknown component"')" nope --json '{}'
  expect "bare component needs arguments" 2 "$(has '"needs --json"')" hbar
  expect "malformed --json exits 2" 2 "$(has '"run with --help"')" hbar --json '{'
  expect "non-object ARGS is rejected" 2 "$(has '"JSON object or array"')" hbar --json '3'
  expect "missing --json-file is reported" 2 "$(has '"No such file"')" hbar --json-file /nonexistent/args.json
  tmp="$(mktemp)"; printf '%s' '{"aria":"x","rows":[["A",5],["B",3]],"total":8}' > "$tmp"
  expect "--json-file renders" 0 "$(has '"63 %"')" hbar --json-file "$tmp"; rm -f "$tmp"
  expect "hbar share rounds half up (5 of 8 = 63 %, 3 of 8 = 38 %)" 0 '
import sys; t = sys.stdin.read()
print("" if "63 %" in t and "38 %" in t else "shares not rounded half up")' \
    hbar --json '{"aria":"x","rows":[["A",5],["B",3]],"total":8}'
  expect "hbar zero total is rejected" 2 "$(has '"total must be a finite positive number"')" hbar --json '{"aria":"x","rows":[["A",3]],"total":0}'
  expect "hbar negative value is an error naming the row" 2 "$(has "\"row 'A'\"")" hbar --json '{"aria":"x","rows":[["A",-5],["B",1]]}'
  expect "hbar missing value names the field" 2 "$(has "\"missing field 'value'\"")" hbar --json '{"aria":"x","rows":[{"label":"A"}]}'
  expect "string rows are rejected" 2 "$(has '"must be an object or a positional array"')" tiles --json '{"items":["Daily"]}'
  expect "a string rows argument is rejected" 2 "$(has '"rows must be a list"')" hbar --json '{"aria":"x","rows":"Daily"}'
  expect "infinite value is an error naming the row" 2 "$(has "\"row 'A'\"")" hbar --json '{"aria":"x","rows":[["A",1e309]]}'
  expect "stacked negative value is an error naming the row" 2 "$(has "\"row 'A'\"")" stacked --json '{"aria":"x","rows":[["A",[-5,10]]],"segments":[["x","s1"],["y","s2"]]}'
  expect "spark negative value is an error" 2 "$(has '"0 or more"')" spark --json '{"values":[-5,-1]}'
  expect "tile without value is an error" 2 "$(has "\"missing field 'value'\"")" tiles --json '{"items":[{"label":"x"}]}'
  expect "hbar infinite total is rejected" 2 "$(has '"total must be a finite positive number"')" hbar --json '{"aria":"x","rows":[["A",3]],"total":1e309}'
  expect "hbar share rounds half up in decimal (0.145 of 1 = 15 %)" 0 "$(has '"15 %"')" hbar --json '{"aria":"x","rows":[["A",0.145]],"total":1}'
  expect "hbar keeps close values distinct" 0 "$(has '"1.234567"')" hbar --json '{"aria":"x","rows":[["A",1.234567]]}'
  expect "spark with 200 values stays inside the viewBox" 0 '
import re, sys; t = sys.stdin.read()
rects = re.findall(r"<rect x=\"([\d.]+)\" y=\"[\d.]+\" width=\"([\d.]+)\"", t)
over = [r for r in rects if float(r[0]) + float(r[1]) > 120.05]
print("" if len(rects) == 200 and not over else "%d rects, %d past x=120" % (len(rects), len(over)))' \
    spark --json "{\"values\":[$(python3 -c 'print(*range(1, 201), sep=",")')]}"
  expect "spark zero values draw zero height" 0 '
import re, sys; t = sys.stdin.read()
hs = re.findall(r"height=\"([^\"]+)\"", t)
print("" if len(hs) == 3 and all(h == "0" for h in hs) else "heights %r" % hs)' \
    spark --json '{"values":[0,0,0]}'
  expect "light hex fill gets dark text" 0 "$(has '"class=\"in dk\""')" ordinal_scale --json '{"variant":"blocks","levels":[{"name":"pale","color":"#fff"}]}'
  expect "ordinal_scale fractional group index names the group" 2 "$(has "\"group 'g1'\"")" ordinal_scale --json '{"levels":[["a","s1"],["b","s2"]],"groups":[{"label":"g1","from":0.5,"to":1}]}'
  expect "stat without value is an error" 2 "$(has "\"stat 'x' is missing field 'value'\"")" stat_row --json '{"items":[{"label":"x"}]}'
  expect "unknown colour token is named" 2 "$(has "\"unknown colour 'red2'\"")" hbar --json '{"aria":"x","rows":[["A",3,"red2"]]}'
  expect "unknown tone is named" 2 "$(has "\"unknown tone 'bad'\"")" tiles --json '{"items":[{"value":"1","label":"x","tone":"bad"}]}'
  expect "unknown process_strip variant is named" 2 "$(has '"unknown process_strip variant"')" process_strip --json '{"steps":[["a","P"]],"variant":"zigzag"}'
  expect "unknown ordinal_scale variant is named" 2 "$(has '"unknown ordinal_scale variant"')" ordinal_scale --json '{"levels":[["a","s1"]],"variant":"pie"}'
  expect "stacked value count must match segments" 2 "$(has '"has 2 values for 3 segments"')" stacked --json '{"aria":"x","rows":[["A",[1,2]]],"segments":[["x","s1"],["y","s2"],["z","dim"]]}'
  expect "ordinal_scale table column count is checked" 2 "$(has '"columns needs 3 names"')" ordinal_scale --json '{"variant":"table","levels":[{"name":"a","color":"s1","cells":["c1","c2"]}],"columns":["Only"]}'
  expect "labels are escaped in SVG text and attributes" 0 '
import sys; t = sys.stdin.read()
bad = [n for n in ("<b>", "\"q\"") if n in t]
print("" if "&lt;b&gt;" in t and "&quot;q&quot;" in t and not bad else "unescaped label")' \
    hbar --json '{"aria":"a \"q\"","rows":[["<b>",3]]}'
done

# ---- palette: theme/palette.css is the one colour source; every active template embeds it
# between the palette markers, and scripts/palette.py swaps a user palette in.
palette_py="$plugin/scripts/palette.py"
default_palette="$plugin/theme/palette.css"
pass() { echo "PASS palette: $*"; }
pfail() { fail "palette: $*"; }

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
xdg="$work/xdg"
alt="$work/alt"
# run palette.py with only the temp config dirs visible, never the real user palette
pal() { env -u AI_DEV_TOOLS_CONFIG_HOME XDG_CONFIG_HOME="$xdg" python3 "$palette_py" "$@"; }

if cmp -s "$skills/structured-report/references/components.css" "$skills/stylized-report/references/components.css"; then
  pass "the two components.css copies are identical"
else
  pfail "the two components.css copies differ"
fi
if cmp -s "$skills/structured-report/scripts/report_components.py" "$skills/stylized-report/scripts/report_components.py"; then
  pass "the two report_components.py copies are identical"
else
  pfail "the two report_components.py copies differ"
fi
if python3 - "$skills/structured-report/references/components.css" <<'PY'
import re, sys
sys.exit(1 if re.search(r"#[0-9A-Fa-f]{3,8}\b|rgba?\(", open(sys.argv[1], encoding="utf-8").read()) else 0)
PY
then pass "components.css holds no colour values"; else pfail "components.css holds a hex or rgb colour"; fi

for skill in structured-report stylized-report structured-presentation; do
  sdir="$skills/$skill"
  latest="$(python3 - "$sdir" <<'PY'
import re, sys
from pathlib import Path
pins = [(tuple(int(n) for n in m.groups()), p) for p in Path(sys.argv[1]).glob("template-v*.html")
        if (m := re.fullmatch(r"template-v(\d+)\.(\d+)\.html", p.name))]
print(max(pins)[1])
PY
)"
  if cmp -s "$sdir/template.html" "$latest"; then
    pass "$skill template.html equals ${latest##*/}"
  else
    pfail "$skill template.html differs from ${latest##*/}"
  fi
  if problem="$(python3 - "$sdir/template.html" "$default_palette" "$sdir/references/components.css" <<'PY'
import os, re, sys
page = open(sys.argv[1], encoding="utf-8").read()
start, end = "/* palette.css start */\n", "\n/* palette.css end */"
if page.count(start) != 1 or page.count(end) != 1:
    sys.exit("palette markers missing or repeated")
block = page[page.index(start) + len(start):page.index(end)]
if block != open(sys.argv[2], encoding="utf-8").read().rstrip("\n"):
    sys.exit("embedded palette differs from theme/palette.css")
style = page[page.index("<style>"):page.index("</style>")]
outside = style.replace(block, "")
if re.search(r"#[0-9A-Fa-f]{3,8}\b|rgba?\(", outside):
    sys.exit("a colour value sits outside the palette block")
if os.path.exists(sys.argv[3]):
    cs, ce = "/* components.css start */\n", "\n/* components.css end */"
    if page.index(start) > page.index(cs):
        sys.exit("palette block comes after the components block")
    comp = page[page.index(cs) + len(cs):page.index(ce)]
    if comp != open(sys.argv[3], encoding="utf-8").read().rstrip("\n"):
        sys.exit("embedded components block differs from references/components.css")
PY
)"; then
    pass "$skill template embeds theme/palette.css verbatim and no colour outside it"
  else
    pfail "$skill: $problem"
  fi

  # apply with no user palette leaves the template byte-identical
  rm -rf "$xdg" "$alt"
  cp "$sdir/template.html" "$work/$skill.html"
  if pal apply "$work/$skill.html" && cmp -s "$work/$skill.html" "$sdir/template.html"; then
    pass "$skill apply without a user palette is a no-op"
  else
    pfail "$skill apply without a user palette changed the file"
  fi

  # apply with a partial user palette: default block first, user block after it, rest of the page untouched
  mkdir -p "$xdg/ai-dev-tools/report"
  printf ':root{--accent:#123456;}\n' > "$xdg/ai-dev-tools/report/palette.css"
  cp "$sdir/template.html" "$work/$skill.html"
  if pal apply "$work/$skill.html" && pal apply "$work/$skill.html" && python3 - "$work/$skill.html" "$sdir/template.html" "$default_palette" <<'PY'
import sys
got, orig = (open(p, encoding="utf-8").read() for p in sys.argv[1:3])
default = open(sys.argv[3], encoding="utf-8").read().rstrip("\n")
start, end = "/* palette.css start */\n", "\n/* palette.css end */"
block = got[got.index(start) + len(start):got.index(end)]
want = default + "\n/* user palette */\n:root{--accent:#123456;}"
ok = block == want and got.replace(block, "") == orig.replace(default, "")
sys.exit(0 if ok else 1)
PY
  then
    pass "$skill apply merges a partial user palette after the default, idempotently"
  else
    pfail "$skill apply did not merge the user palette as expected"
  fi
done

printf '<p>no markers</p>\n' > "$work/plain.html"
rc=0; pal apply "$work/plain.html" 2>/dev/null || rc=$?
if [[ "$rc" == 2 ]]; then pass "apply on a file without markers exits 2"; else pfail "apply without markers exited $rc, want 2"; fi

printf ':root{--accent:#123456;}</style><script>x()</script>\n' > "$xdg/ai-dev-tools/report/palette.css"
cp "$skills/structured-report/template.html" "$work/inject.html"
rc=0; pal apply "$work/inject.html" 2>/dev/null || rc=$?
if [[ "$rc" == 2 ]] && cmp -s "$work/inject.html" "$skills/structured-report/template.html"; then
  pass "a user palette holding markup is refused and the file is left alone"
else
  pfail "a user palette holding markup: exit $rc, want 2 with the file unchanged"
fi

rm -rf "$xdg"
if [[ "$(pal path)" == "$default_palette" ]]; then pass "path names the plugin default when no user palette exists"; else pfail "path without a user palette: $(pal path)"; fi
created="$(pal init)"
if [[ "$created" == "$xdg/ai-dev-tools/report/palette.css" ]] && cmp -s "$created" "$default_palette" && [[ "$(pal path)" == "$created" ]]; then
  pass "init copies the default to the XDG location and path then names it"
else
  pfail "init printed '$created'"
fi
mkdir -p "$alt/report"
printf ':root{--accent:#654321;}\n' > "$alt/report/palette.css"
got="$(AI_DEV_TOOLS_CONFIG_HOME="$alt" XDG_CONFIG_HOME="$xdg" python3 "$palette_py" path)"
if [[ "$got" == "$alt/report/palette.css" ]]; then pass "AI_DEV_TOOLS_CONFIG_HOME wins over XDG_CONFIG_HOME"; else pfail "path with AI_DEV_TOOLS_CONFIG_HOME: $got"; fi
mkdir -p "$work/empty"
got="$(AI_DEV_TOOLS_CONFIG_HOME="$work/empty" XDG_CONFIG_HOME="$xdg" python3 "$palette_py" path)"
if [[ "$got" == "$xdg/ai-dev-tools/report/palette.css" ]]; then
  pass "an AI_DEV_TOOLS_CONFIG_HOME without a palette falls through to the XDG palette"
else
  pfail "path with an empty AI_DEV_TOOLS_CONFIG_HOME: $got"
fi

# A page that quotes the marker text in its body still receives the current user palette.
printf ':root{--accent:#123456;}\n' > "$xdg/ai-dev-tools/report/palette.css"
cp "$skills/structured-report/template.html" "$work/quoted.html"
python3 - "$work/quoted.html" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
s = s.replace("<main>", "<main>\n<p><code>/* palette.css start */</code> and <code>/* palette.css end */</code></p>", 1)
open(p, "w", encoding="utf-8").write(s)
PY
if pal apply "$work/quoted.html" && grep -q '<code>/\* palette.css end \*/</code>' "$work/quoted.html" && grep -q -- '--accent:#123456' "$work/quoted.html"; then
  pass "apply ignores marker text quoted in the page body"
else
  pfail "apply failed on a page that quotes the marker text"
fi

exit "$status"
