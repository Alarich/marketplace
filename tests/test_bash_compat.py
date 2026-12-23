from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_run_parts_rejects_empty_item_directory(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    runner = lib / "run-parts"
    shutil.copy2(ROOT / "devtools" / "lib" / "run-parts", runner)
    (tmp_path / "demo.d").mkdir()

    result = subprocess.run(
        ["bash", str(runner), "demo"],
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 1
    assert "no numbered checks" in result.stderr


def shell_files() -> list[Path]:
    folders = (ROOT / "devtools", ROOT / ".githooks")
    files = [path for folder in folders for path in folder.rglob("*")]
    return [
        path
        for path in files
        if path.is_file()
        and (path.suffix == ".sh" or b"bash" in path.read_bytes().split(b"\n", 1)[0])
    ]


def test_shell_checks_do_not_rely_on_errexit_that_bash_3_ignores() -> None:
    """macOS Bash 3.2 ignores set -e for a failing [[ ]], (( )) or ( ... )."""
    found = []
    files = shell_files()
    assert ROOT / ".githooks/validate-snapshot" in files
    for path in files:
        lines = path.read_text(encoding="utf-8").splitlines() + [""]
        for number, line in enumerate(lines[:-1]):
            text, following = line.strip(), lines[number + 1].strip()
            condition = re.fullmatch(r"\[\[ .* \]\]|\(\(.*\)\)", text)
            # The last command of a function is its result, which the caller tests.
            if condition and following != "}":
                found.append(f"{path.relative_to(ROOT)}:{number + 1}: {text}")
            # A hook must test a subshell's status itself. The smoke items check
            # the output their subshells write.
            hook = path.parent.name == ".githooks"
            if hook and line == ")" and not re.match(r"#|status=\$\?", following):
                found.append(f"{path.relative_to(ROOT)}:{number + 1}: subshell")
    assert found == []


def test_smoke_expect_names_the_failed_check(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; expect test 1 -eq 1; expect test 1 -eq 2; echo reached',
            "_",
            str(ROOT / "devtools/lib/smoke-env.sh"),
        ],
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "smoke check failed: test 1 -eq 2" in result.stderr
