import hashlib
import json
import runpy
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "openwiki-onboarding/skills/openwiki-onboarding/scripts/snapshot.py"
)
snapshot = runpy.run_path(str(SCRIPT))
main = snapshot["main"]


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    selection = tmp_path / "selection"
    selection.write_text("guide.md\n", encoding="utf-8")
    (root / "guide.md").write_bytes(b"# Guide\n")
    output = tmp_path / "snapshot"
    return root, selection, output


def test_round_trip(project, tmp_path):
    root, selection, output = project
    data = (
        "Préface\r\n# Préparer ###\r\n## Détail\r\n"
        "| Key | Value |\r\n| --- | --- |\r\n| Retry | 2 |\r\n"
        "````md\r\n# Inside fence\r\n```\r\n## Still fenced\r\n````\r\n"
        "~~~\r\n# Also fenced\r\n~~~\r\n"
        "## Détail\r\n" + "x" * 100_000
    ).encode()
    (root / "guide.md").write_bytes(data)
    (root / "empty.txt").touch()
    selection.write_text("guide.md\nempty.txt\n", encoding="utf-8")
    assert main(["build", *map(str, project)]) == 0
    assert main(["verify", *map(str, project)]) == 0
    copy = output / "files/guide.md"
    assert copy.read_bytes() == data
    assert (output / "files/empty.txt").read_bytes() == b""
    index = json.loads((output / "index.json").read_bytes())
    doc = index["documents"]["guide.md"]
    assert doc["sha256"] == hashlib.sha256(data).hexdigest()
    assert doc["size"] == len(data)
    sections = doc["sections"]
    assert [row["path"] for row in sections] == [
        [],
        ["Préparer"],
        ["Préparer", "Détail"],
        ["Préparer", "Détail"],
    ]
    assert [row["lines"] for row in sections] == [[1, 1], [2, 2], [3, 14], [15, 16]]
    last_end = 0
    for row in sections:
        start, end = row["bytes"]
        first, last = row["lines"]
        assert start == last_end
        assert data[start:end] == b"".join(
            data.splitlines(keepends=True)[first - 1 : last]
        )
        last_end = end
    assert last_end == len(data)
    assert index["documents"]["empty.txt"]["sections"] == []
    second = tmp_path / "second"
    selection.write_text("empty.txt\nguide.md\n", encoding="utf-8")
    main(["build", str(root), str(selection), str(second)])
    assert (second / "index.json").read_bytes() == (output / "index.json").read_bytes()


def test_bom_and_inline_backticks_preserve_heading_ranges():
    data = b"\xef\xbb\xbf# Start\r\n```a ` b```\r\n## End"
    assert snapshot["sections"](data) == [
        {"path": ["Start"], "lines": [1, 2], "bytes": [0, data.index(b"##")]},
        {
            "path": ["Start", "End"],
            "lines": [3, 3],
            "bytes": [data.index(b"##"), len(data)],
        },
    ]


@pytest.mark.parametrize("divider", [b"* * *", b"- - -", b"*\t**  * ", b"_ _ _"])
def test_thematic_break_does_not_start_a_list(divider):
    data = divider + b"\n  # Start\n" + divider + b"\n  ~~~sh\n# comment\n  ~~~\n## End"
    rows = snapshot["sections"](data)
    assert [row["path"] for row in rows] == [[], ["Start"], ["Start", "End"]]
    assert rows[1]["lines"] == [2, 6]
    assert rows[1]["bytes"] == [len(divider) + 1, data.index(b"## End")]


@pytest.mark.parametrize(
    "item", [b"- example", b"+", b"1. item", b"*     code", b"- * -"]
)
def test_list_blocks_do_not_split_or_hide_sections(item):
    data = b"# Start\n" + item + b"\n\n   ## Nested\n   ```\n# End\n  ## Real"
    rows = snapshot["sections"](data)
    assert [row["path"] for row in rows] == [["Start"], ["End"], ["End", "Real"]]
    assert rows[0]["bytes"] == [0, data.index(b"# End")]
    assert rows[0]["lines"] == [1, 5]


@pytest.mark.parametrize(
    "change",
    ["source", "index", "bytes", "extra", "missing", "link", "missing-output"],
)
def test_verify_rejects_changes(project, change):
    root, _, output = project
    target = output / "files/guide.md"
    if change != "missing-output":
        main(["build", *map(str, project)])
    if change == "source":
        (root / "guide.md").write_text("New text\n", encoding="utf-8")
    elif change == "index":
        index_path = output / "index.json"
        index = json.loads(index_path.read_bytes())
        index["documents"]["guide.md"]["sections"][0]["bytes"][1] -= 1
        index_path.write_text(json.dumps(index), encoding="utf-8")
    elif change == "bytes":
        target.write_bytes(b"# Guide\r\n")
    elif change == "extra":
        (output / "files/extra.md").touch()
    elif change == "missing":
        target.unlink()
    elif change == "link":
        target.unlink()
        target.symlink_to(root / "guide.md")
    with pytest.raises(SystemExit, match="1"):
        main(["verify", *map(str, project)])


@pytest.mark.parametrize(
    "paths",
    [
        "",
        "guide.md\nguide.md\n",
        "../guide.md\n",
        "docs//guide.md\n",
        "/guide.md\n",
        ".hidden.md\n",
        "blob.bin\n",
        "missing.md\n",
        "alias.md\n",
        "linked/guide.md\n",
        "folder.md\n",
    ],
)
def test_build_rejects_invalid_selection(project, paths):
    root, selection, output = project
    (root / "alias.md").symlink_to(root / "guide.md")
    (root / "linked").symlink_to(root, target_is_directory=True)
    (root / "folder.md").mkdir()
    selection.write_text(paths, encoding="utf-8")
    with pytest.raises(SystemExit, match="1"):
        main(["build", *map(str, project)])
    assert not output.exists()


@pytest.mark.parametrize("path", ["docs\\guide.md", "C:/guide.md", "docs/D:guide.md"])
def test_nonportable_paths_rejected_before_io(tmp_path, path):
    with pytest.raises(ValueError, match="canonical"):
        snapshot["source_path"](tmp_path, path)


@pytest.mark.parametrize("data", [b"\x00", b"\xff", b"legacy\rtext\r"])
def test_build_rejects_non_text(project, data):
    root, _, output = project
    (root / "guide.md").write_bytes(data)
    with pytest.raises(SystemExit, match="1"):
        main(["build", *map(str, project)])
    assert not output.exists()


def test_refuse_overwrite_or_in_tree_output(project):
    root, selection, output = project
    output.mkdir()
    marker = output / "keep"
    marker.touch()
    for path in (output, root / "snapshot"):
        with pytest.raises(SystemExit, match="1"):
            main(["build", str(root), str(selection), str(path)])
    assert marker.is_file()
    assert not (root / "snapshot").exists()


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_failed_build_cleans_up_its_own_output(project, monkeypatch, error):
    _, _, output = project

    def fail(_path, _data):
        raise error("write failed")

    monkeypatch.setattr(Path, "write_bytes", fail)
    with pytest.raises(SystemExit if error is OSError else KeyboardInterrupt):
        main(["build", *map(str, project)])
    assert not output.exists()
