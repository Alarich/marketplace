from __future__ import annotations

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
