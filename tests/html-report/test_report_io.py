"""Regression cases for report inputs and palette replacement."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "html-report"
PALETTE = PLUGIN / "scripts" / "palette.py"


def run_cli(script, *args):
    return subprocess.run(
        [sys.executable, script, *args], capture_output=True, text=True, timeout=5
    )


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_components_reject_fifo_and_invalid_chart_inputs(skill, tmp_path):
    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"
    fifo = tmp_path / "input.json"
    os.mkfifo(fifo)
    cases = [
        (("hbar", "--json-file", fifo), "must be a regular file"),
        (
            ("hbar", "--json", '{"aria":"x","rows":[["A",true]]}'),
            "field 'value' must be a number",
        ),
        (
            ("hbar", "--json", '{"aria":"x","rows":[["A",1]],"total":"many"}'),
            "total must be a number, got 'many'",
        ),
        (
            (
                "stacked",
                "--json",
                '{"aria":"x","rows":[["A",[1e308,1e308]]],"segments":[["x"],["y"]]}',
            ),
            "row 'A': total must be finite",
        ),
        (("hbar", "--json", "[" * 2000 + "]" * 2000), "run with --help"),
    ]
    for args, diagnostic in cases:
        result = run_cli(script, *args)
        assert result.returncode == 2, result.stderr
        assert diagnostic in result.stderr
        assert "Traceback" not in result.stderr

    result = run_cli(script, "hbar", "--json", '{"aria":"x","rows":[["A",1e308]]}')
    assert result.returncode == 0, result.stderr
    assert "<svg" in result.stdout


def test_palette_rejects_fifo(tmp_path):
    fifo = tmp_path / "report.html"
    os.mkfifo(fifo)
    result = run_cli(PALETTE, "apply", fifo)
    assert result.returncode == 2
    assert "must be a regular file" in result.stderr


def test_palette_keeps_original_when_replace_fails(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("palette", PALETTE)
    assert spec and spec.loader
    palette = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(palette)
    report = tmp_path / "report.html"
    original = f"<style>{palette.START}\n:root{{}}\n{palette.END}</style>"
    report.write_text(original, encoding="utf-8")
    report.chmod(0o640)
    alias = tmp_path / "alias.html"
    alias.symlink_to(report)
    monkeypatch.setattr(palette, "user_palette", lambda: None)

    def fail_replace(source, destination):
        assert destination == report
        assert Path(source).stat().st_mode & 0o777 == 0o640
        assert palette.DEFAULT.read_text(encoding="utf-8").strip() in Path(
            source
        ).read_text(encoding="utf-8")
        raise OSError("replacement failed")

    with monkeypatch.context() as patch:
        patch.setattr(palette.os, "replace", fail_replace)
        with pytest.raises(OSError, match="replacement failed"):
            palette.apply(alias)
    assert report.read_text(encoding="utf-8") == original
    assert set(tmp_path.iterdir()) == {report, alias}

    palette.apply(alias)
    assert alias.is_symlink()
    assert report.read_text(encoding="utf-8") != original
    assert report.stat().st_mode & 0o777 == 0o640


def test_palette_requires_markers_inside_a_style_element(tmp_path):
    report = tmp_path / "report.html"
    markers = "/* palette.css start */ original /* palette.css end */"
    for original in (f"<pre>{markers}</pre>", f"<!-- <style>{markers}</style> -->"):
        report.write_text(original, encoding="utf-8")
        result = run_cli(PALETTE, "apply", report)
        assert result.returncode == 2, result.stderr
        assert report.read_text(encoding="utf-8") == original
    report.write_text(
        f"<pre>{markers}</pre>\n<STYLE>{markers}</STYLE>", encoding="utf-8"
    )
    result = run_cli(PALETTE, "apply", report)
    assert result.returncode == 0, result.stderr
    assert report.read_text(encoding="utf-8").startswith(f"<pre>{markers}</pre>")


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_components_preserve_exact_counts_and_diagnose_malformed_text(skill):
    import json
    from xml.etree import ElementTree

    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"
    args = {
        "aria": "x",
        "rows": [["Maximum requests over the period", 9007199254740993]],
        "unit": " requests per 100,000 active users per month",
    }
    for component in ("hbar", "dot_plot"):
        result = run_cli(script, component, "--json", json.dumps(args))
        assert result.returncode == 0, result.stderr
        assert "9007199254740993" in result.stdout
        assert "9007199254740992" not in result.stdout
        svg = ElementTree.fromstring(result.stdout)
        assert float(svg.attrib["viewBox"].split()[2]) > 540

    result = run_cli(script, "spark", "--json", '{"values":"123"}')
    assert result.returncode == 2
    assert "must be an array" in result.stderr
    result = run_cli(script, "hbar", "--json", r'{"aria":"\ud800","rows":[["A",1]]}')
    assert result.returncode == 2
    assert "invalid Unicode" in result.stderr
    assert not result.stdout


def test_deck_validation_accepts_escaped_ids(tmp_path):
    skill = PLUGIN / "skills" / "structured-presentation"
    instructions = (skill / "SKILL.md").read_text(encoding="utf-8")
    validator = instructions.split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
    deck = tmp_path / "deck.html"
    deck.write_text(
        '<html lang="en"><main><section class="slide closing" id="a&amp;b">'
        '<a href="#a%26b">Topic</a><a href="#slide:1">Start</a>'
        '<footer class="docfoot">structured-presentation v0.2 · 2026-01-01 02:03</footer>'
        "</section></main></html>",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-c", validator, deck, "0.2"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_palette_preserves_crlf_and_quoted_markers(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_DEV_TOOLS_CONFIG_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    destination = tmp_path / "ai-dev-tools" / "report" / "palette.css"
    destination.parent.mkdir(parents=True)
    destination.write_text(":root { --ink: blue; }\n", encoding="utf-8")
    report = tmp_path / "deck.html"
    start = b"<html>\r\n<style>/* palette.css start */\r\n"
    end = b"/* palette.css end */</style>\r\n<p>/* palette.css end */</p>\r\n"
    report.write_bytes(start + b"\r\n" + end)
    result = run_cli(PALETTE, "apply", report)
    assert result.returncode == 0, result.stderr
    content = report.read_bytes()
    assert content.startswith(start)
    assert content.endswith(end)
    assert b":root { --ink: blue; }\r\n" in content
    assert b"\n" not in content.replace(b"\r\n", b"")
    assert run_cli(PALETTE, "apply", report).returncode == 0
    assert report.read_bytes() == content


def test_palette_diagnoses_symlink_loop_and_invalid_init_target(tmp_path, monkeypatch):
    report = tmp_path / "deck.html"
    report.symlink_to(report)
    result = run_cli(PALETTE, "apply", report)
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "palette.py:" in result.stderr

    monkeypatch.delenv("AI_DEV_TOOLS_CONFIG_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    destination = tmp_path / "ai-dev-tools" / "report" / "palette.css"
    destination.mkdir(parents=True)
    result = run_cli(PALETTE, "init")
    assert result.returncode != 0
    assert not result.stdout
    assert str(destination) in result.stderr


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_components_render_dense_charts_and_all_chips(skill):
    import json
    from xml.etree import ElementTree

    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"

    def render(component, **args):
        result = run_cli(script, component, "--json", json.dumps(args))
        assert result.returncode == 0, result.stderr
        return ElementTree.fromstring(result.stdout)

    spark = render("spark", values=[1] * 2500)
    assert len(spark) == 2500
    assert all(float(bar.attrib["width"]) > 0 for bar in spark)

    levels = [{"name": f"Level {i}", "color": "accent"} for i in range(182)]
    for variant in ["blocks", "ladder"]:
        svg = render("ordinal_scale", levels=levels, variant=variant)
        bars = svg.findall("rect")
        assert len(bars) == len(levels)
        assert all(float(bar.attrib["width"]) > 0 for bar in bars)

    chips = render(
        "ordinal_scale",
        levels=levels[:3],
        variant="chips",
        groups=[{"label": "First", "from": 0, "to": 0}],
    )
    text = list(chips.itertext())
    for i in range(3):
        assert text.count(f"Level {i}") == 1

    label = "W" * 100
    chart = render(
        "stacked",
        rows=[["A", [1]]],
        segments=[["x", "accent"]],
        aria="x",
        n_label=label,
    )
    total = chart.find('text[@class="pc"]')
    assert total.text == label + "=1"
    assert float(chart.attrib["viewBox"].split()[2]) >= float(total.attrib["x"]) + 1200


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_components_validate_table_and_heading_and_read_flag_named_file(
    skill, tmp_path, monkeypatch
):
    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"
    result = run_cli(
        script,
        "ordinal_scale",
        "--json",
        '{"variant":"table","levels":[{"name":"Level","cells":"abc"}]}',
    )
    assert result.returncode == 2
    assert "cells must be an array" in result.stderr
    result = run_cli(
        script, "numbered_heading", "--json", '{"number":1,"title":"Test","level":2.9}'
    )
    assert result.returncode == 2
    assert "level must be 2 or 3" in result.stderr

    monkeypatch.chdir(tmp_path)
    (tmp_path / "--help").write_text('{"values":[1,2]}', encoding="utf-8")
    result = run_cli(script, "spark", "--json-file", "--help")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("<svg")

    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        process = subprocess.run(
            [sys.executable, script, "--demo"],
            stdout=write_end,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
    finally:
        os.close(write_end)
    assert process.returncode == 0, process.stderr
    assert not process.stderr


def test_deck_validation_accepts_numeric_language_and_caller_literals(tmp_path):
    skill = PLUGIN / "skills" / "structured-presentation"
    instructions = (skill / "SKILL.md").read_text(encoding="utf-8")
    validator = instructions.split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
    deck = tmp_path / "deck.html"
    stamp = "structured-presentation v0.3 · 2026-01-01 02:03"
    original = (
        '<html lang="es-419"><main><section class="slide closing">'
        "<p>Use YYYY-MM-DD or HH:MM and the literal [Name].</p>"
        f'<footer class="docfoot">{stamp}</footer></section></main></html>'
    )
    for source, expected in (
        (original, ""),
        (original.replace(stamp, "") + f"<p>{stamp}</p>", "closing footer"),
        (
            original.replace(
                'class="slide closing"', 'class="slide closing" data-template-example'
            ),
            "template example",
        ),
    ):
        deck.write_text(source, encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-c", validator, deck, "0.3"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == bool(expected), result.stdout + result.stderr
        assert expected in result.stdout


def test_palette_init_expands_override_and_publishes_only_complete_palette(
    tmp_path, monkeypatch
):
    spec = importlib.util.spec_from_file_location("palette", PALETTE)
    assert spec and spec.loader
    palette = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(palette)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_DEV_TOOLS_CONFIG_HOME", "~/custom-config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    bundled = tmp_path / "bundled.css"
    monkeypatch.setattr(palette, "DEFAULT", bundled)
    destination = tmp_path / "custom-config" / "report" / "palette.css"

    assert palette.main(["init"]) == 1
    assert not destination.exists()
    bundled.write_text(":root { --ink: blue; }\n", encoding="utf-8")
    assert palette.main(["init"]) == 0
    assert palette.in_effect() == destination
    assert destination.read_text(encoding="utf-8") == bundled.read_text(
        encoding="utf-8"
    )
    assert [p.name for p in destination.parent.iterdir()] == ["palette.css"]


def test_deck_validation_requires_actual_ids(tmp_path):
    instructions = (
        PLUGIN / "skills" / "structured-presentation" / "SKILL.md"
    ).read_text(encoding="utf-8")
    validator = instructions.split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
    deck = tmp_path / "deck.html"
    source = (
        '<html lang="en"><main><section class="slide closing">'
        '<p data-id="details">Details</p><a href="#details">Link</a>'
        '<footer class="docfoot">structured-presentation v0.4 · 2026-01-01 02:03</footer>'
        "</section></main></html>"
    )
    for markup, code in (
        (source, 1),
        (source.replace('data-id="details"', "id='details'"), 0),
    ):
        deck.write_text(markup, encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-c", validator, deck, "0.4"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == code, result.stdout + result.stderr
        assert ("href #details unresolved" in result.stdout) == bool(code)


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_components_preserve_dense_chart_geometry_and_exact_integer_shares(skill):
    import json
    from xml.etree import ElementTree

    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"

    def render(component, **args):
        result = run_cli(script, component, "--json", json.dumps(args))
        assert result.returncode == 0, result.stderr
        return ElementTree.fromstring(result.stdout)

    for component in ("hbar", "dot_plot"):
        svg = render(
            component,
            rows=[["W" * 27, 2900000000000000]],
            aria="x",
            total=20000000000000001,
        )
        assert any("14 %" in text for text in svg.itertext())
        for label in svg.findall("text[@class='lab']/tspan"):
            assert float(label.attrib["x"]) >= 13 * len(label.text)

    chart = render(
        "stacked",
        rows=[["A", [1, 10000]]],
        segments=[["Small", "accent"], ["Large", "muted"]],
        aria="x",
    )
    segment = chart.find("rect")
    assert 0 < float(segment.attrib["width"]) < 0.05
    assert "Small: 1 of 10001" in chart.findtext("desc")

    rail = render("process_strip", steps=[["Step", "Actor"]] * 25, variant="rail")
    markers = rail.findall("circle")
    centers = [float(marker.attrib["cx"]) for marker in markers]
    assert len(centers) == 25
    assert (
        min(right - left for left, right in zip(centers, centers[1:], strict=False))
        >= 27
    )


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_components_preserve_chip_order_and_distinguish_nested_ladder_groups(skill):
    import json
    from xml.etree import ElementTree

    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"

    def render(variant, groups):
        result = run_cli(
            script,
            "ordinal_scale",
            "--json",
            json.dumps(
                {
                    "levels": [[name, "accent"] for name in ("Low", "Mid", "High")],
                    "variant": variant,
                    "groups": groups,
                }
            ),
        )
        assert result.returncode == 0, result.stderr
        return ElementTree.fromstring(result.stdout)

    middle = {"label": "Middle", "from": 1, "to": 1}
    whole = {"label": "Whole", "from": 0, "to": 2}
    for groups in ([middle], [middle, whole]):
        chips = render("chips", groups)
        assert [
            "".join(node.itertext())
            for node in chips.iter()
            if node.attrib.get("role") == "listitem"
        ] == [
            "Low",
            "Mid",
            "High",
        ]

    ladder = render("ladder", [middle, whole])
    labels = ladder.findall("text[@class='cap']/tspan")
    assert {label.text for label in labels} == {"Middle", "Whole"}
    assert len({label.attrib["y"] for label in labels}) == 2


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
def test_process_strip_defaults_avoid_colours_the_caller_assigned(skill):
    import json
    import re

    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"

    def colours(actors):
        steps = [["plan", "Agent"], ["approve", "Person"], ["ship", "Robot"]]
        args = {"steps": steps, "variant": "cards", "actors": actors}
        result = run_cli(script, "process_strip", "--json", json.dumps(args))
        assert result.returncode == 0, result.stderr
        return re.findall(r"border-top-color:var\(--(\w+)\)", result.stdout)

    assert colours(None) == ["accent", "warn", "s2"]
    assert colours({"Agent": "ok"}) == ["ok", "warn", "s2"]
    assert colours({"Agent": "warn"}) == ["warn", "accent", "s2"]


@pytest.mark.parametrize("skill", ["structured-report", "stylized-report"])
@pytest.mark.parametrize("component", ["hbar", "dot_plot", "stacked"])
def test_labels_that_fit_the_column_are_shown_in_full(skill, component):
    import json
    from xml.etree import ElementTree

    names = ["authentication-api", "authentication-web"]
    value = [1] if component == "stacked" else 1
    args = {"aria": "x", "rows": [[name, value] for name in names]}
    if component == "stacked":
        args["segments"] = [["All", "accent"]]
    script = PLUGIN / "skills" / skill / "scripts" / "report_components.py"
    result = run_cli(script, component, "--json", json.dumps(args))
    assert result.returncode == 0, result.stderr
    svg = ElementTree.fromstring(result.stdout)
    labels = svg.findall("text[@class='lab']/tspan")
    assert [label.text for label in labels] == names
    # A wide default font such as DejaVu Sans needs about 7 units per character here.
    assert all(float(label.attrib["x"]) >= 7 * 18 for label in labels)
