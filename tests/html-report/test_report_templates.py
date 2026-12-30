"""Regression cases for chart geometry, deck validation and the templates' scripts.

The template cases drive Playwright's headless shell and are skipped without it."""

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "html-report"


def run_cli(script, *args):
    return subprocess.run(
        [sys.executable, script, *args], capture_output=True, text=True, check=False
    )


def load_components(skill):
    path = PLUGIN / "skills" / skill / "scripts" / "report_components.py"
    spec = importlib.util.spec_from_file_location("report_components", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.COMPONENTS


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_components_reserve_room_for_wide_glyphs(skill):
    components = load_components(skill)

    def render(component, **args):
        return ElementTree.fromstring(components[component](**args))

    unit = "件" * 12
    for component in ("hbar", "dot_plot"):
        svg = render(component, rows=[["A", 5], ["B", 3]], aria="x", unit=unit)
        width = float(svg.attrib["viewBox"].split()[2])
        for value in svg.findall("text[@class='val']"):
            assert float(value.attrib["x"]) + 14.5 * len(unit) < width

    for label in ("WWWW", "工程進捗"):
        for variant in ("chevron", "rail"):
            svg = render("process_strip", steps=[[label, "A"]] * 60, variant=variant)
            pitch = float(svg.attrib["viewBox"].split()[2]) / 60
            captions = svg.findall("text[@class='cap']/tspan")
            assert len(captions) == 60
            for caption in captions:
                assert 11.5 * len(caption.text) <= pitch, (variant, caption.text)


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_component_snippet_survives_a_closed_pipe(skill):
    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        process = subprocess.run(
            [sys.executable, script, "spark", "--json", '{"values":[1,2]}'],
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
        )
    finally:
        os.close(write_end)
    assert process.returncode == 0, process.stderr
    assert not process.stderr


def test_deck_validation_separates_dark_mode_features_from_literals(tmp_path):
    instructions = (
        PLUGIN / "skills" / "structured-presentation" / "SKILL.md"
    ).read_text(encoding="utf-8")
    validator = instructions.split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
    deck = tmp_path / "deck.html"
    source = (
        '<html lang="en"><head><style>p{margin:0}</style></head>'
        '<body><main><section class="slide closing">'
        "<pre><code>@media (prefers-color-scheme: dark){} [data-theme]</code></pre>"
        '<p><a href="https://example.com/prefers-color-scheme">Docs</a></p>'
        '<footer class="docfoot">structured-presentation v0.5 · 2026-01-01 02:03</footer>'
        "</section></main></body></html>"
    )
    for markup, code in (
        (source, 0),
        (source.replace("p{", "@media (prefers-color-scheme:dark){}p{"), 1),
        (source.replace("<body>", '<body data-theme="dark">'), 1),
        (source.replace("<body>", '<body style="color-scheme: dark">'), 1),
        (
            source.replace(
                "</body>", "<script>document.body.dataset;'data-theme'</script></body>"
            ),
            1,
        ),
    ):
        deck.write_text(markup, encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-c", validator, deck, "0.5"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == code, result.stdout + result.stderr
        assert ("dark-mode remnant" in result.stdout) == bool(code)


def browse(tmp_path, page, script, width, height):
    """Runs `script` in the page and returns the JSON value it passes to done()."""
    cache = Path.home() / ".cache" / "ms-playwright"
    browsers = sorted(cache.glob("chromium_headless_shell-*/*/chrome-headless-shell"))
    if not browsers:
        pytest.skip("needs Playwright's chrome-headless-shell")
    harness = (
        "<script>window.addEventListener('load',function(){"
        "function done(v){document.documentElement.setAttribute('data-result',"
        "encodeURIComponent(JSON.stringify(v)));}" + script + "});</script>"
    )
    path = tmp_path / "page.html"
    path.write_text(page.replace("</body>", harness + "</body>"), encoding="utf-8")
    result = subprocess.run(
        [
            browsers[-1],
            "--no-sandbox",
            f"--user-data-dir={tmp_path / 'profile'}",
            f"--window-size={width},{height}",
            "--virtual-time-budget=3000",
            "--dump-dom",
            path.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    found = re.search(r'<html[^>]*\sdata-result="([^"]*)"', result.stdout)
    assert found, result.stderr
    return json.loads(unquote(found[1]))


def deck_page(*slides):
    """The active deck template with its example slides replaced."""
    page = (PLUGIN / "skills" / "structured-presentation" / "template.html").read_text(
        encoding="utf-8"
    )
    head, rest = page.split('data-notes-label="Speaker notes">', 1)
    return (
        head
        + 'data-notes-label="Speaker notes">'
        + "".join(
            f'<section class="slide bullets"><div class="body">{s}</div></section>'
            for s in slides
        )
        + "</main>"
        + rest.split("</main>", 1)[1]
    )


LONG_CODE = f"<pre><code>{'x' * 400}</code></pre>"
SHORT_CODE = "<pre><code>x = 1</code></pre>"
PRESS_O = "document.dispatchEvent(new KeyboardEvent('keydown',{key:'o'}));"
FLAGGED = (
    "done([].map.call(document.querySelectorAll('.slide'),"
    "function(s){return s.classList.contains('too-full');}));"
)


def test_deck_flags_code_lines_wider_than_their_block(tmp_path):
    page = deck_page(LONG_CODE, SHORT_CODE)
    assert browse(tmp_path, page, PRESS_O + FLAGGED, 1920, 1080) == [True, False]


def test_phone_overview_checks_fit_at_presentation_size(tmp_path):
    page = deck_page("<p>Fits</p>", '<div style="height:1200px"></div>')
    script = (
        "var seen=[],get=Object.getOwnPropertyDescriptor(Element.prototype,'clientWidth').get;"
        "Object.defineProperty(Element.prototype,'clientWidth',{get:function(){"
        "var v=get.call(this);if(this.matches('.slide'))seen.push(v);return v;}});"
        + PRESS_O
        + "done({seen:seen,after:get.call(document.querySelector('.slide')),"
        "flags:[].map.call(document.querySelectorAll('.slide'),"
        "function(s){return s.classList.contains('too-full');})});"
    )
    result = browse(tmp_path, page, script, 390, 844)
    assert result["seen"] and set(result["seen"]) == {1920}
    assert result["after"] < 390
    assert result["flags"] == [False, True]


def test_clicking_a_scroller_keeps_the_slide(tmp_path):
    page = deck_page(LONG_CODE, SHORT_CODE, "<p>Last</p>")
    script = """
      var out=[], click=function(){
        document.querySelector('.slide.active pre').dispatchEvent(
          new MouseEvent('click',{bubbles:true,clientX:window.innerWidth-5}));
        out.push(document.getElementById('hud-n').textContent);
      };
      click();
      document.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight'}));
      click();
      done(out);
    """
    assert browse(tmp_path, page, script, 1920, 1080) == ["1", "3"]


def test_deck_print_ignores_phone_layout_and_overview_outlines(tmp_path):
    page = deck_page(
        '<div class="tiles"><div class="tile">A</div><div class="tile">B</div></div>'
        + LONG_CODE,
        LONG_CODE,
    )
    # Swap the media types so the screen renders what the printer would.
    page = page.replace("@media screen", "@media PRINTER")
    page = page.replace("@media print", "@media screen")
    page = page.replace("@media PRINTER", "@media print")
    script = (
        "var flow=getComputedStyle(document.querySelector('.tiles')).gridAutoFlow;"
        + PRESS_O
        + "done({flow:flow,outlines:[].map.call(document.querySelectorAll('.slide'),"
        "function(s){return getComputedStyle(s).outlineStyle;})});"
    )
    result = browse(tmp_path, page, script, 600, 800)
    assert result == {"flow": "column", "outlines": ["none", "none"]}


def test_chapter_bar_keeps_a_chapter_that_cannot_reach_the_top(tmp_path):
    page = (PLUGIN / "skills" / "stylized-report" / "template.html").read_text(
        encoding="utf-8"
    )
    # A long first finding; the last chapters are then too short to scroll to the top.
    page = page.replace(
        '<section id="finding-1">',
        '<section id="finding-1"><div style="height:3000px"></div>',
    )
    # The headless dump draws no frames, so the tracker has to run without them.
    page = page.replace(
        "<head>",
        "<head><script>window.requestAnimationFrame=function(f){f();return 0;};</script>",
    )
    script = """
      var link=function(id){return document.querySelector('.chapters a[href="'+id+'"]');};
      var out=[
        function(){link('#recommendations').click();},
        function(){window.scrollTo(0,1500);},
        function(){link('#finding-1').click();},
        function(){window.scrollTo(0,document.documentElement.scrollHeight);}
      ].map(function(step){
        step();
        window.dispatchEvent(new Event('scroll'));
        return document.querySelector('.chapters .on').getAttribute('href');
      });
      done(out);
    """
    assert browse(tmp_path, page, script, 1200, 1400) == [
        "#recommendations",
        "#finding-1",
        "#finding-1",
        "#method",
    ]
