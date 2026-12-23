import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_marketplace_has_full_smoke_coverage():
    result = subprocess.run(
        [ROOT / "devtools" / "lib" / "smoke-coverage"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_full_smoke_checks_marketplace_coverage_before_running_items(tmp_path):
    marketplace = tmp_path / ".claude-plugin"
    marketplace.mkdir()
    (marketplace / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "first"}, {"name": "new-plugin"}]}),
        encoding="utf-8",
    )
    devtools = tmp_path / "devtools"
    lib = devtools / "lib"
    lib.mkdir(parents=True)
    for name in ("run-parts", "smoke-coverage", "plugin_checks.py"):
        shutil.copy2(ROOT / "devtools" / "lib" / name, lib)
    smoke = devtools / "smoke"
    shutil.copy2(ROOT / "devtools" / "smoke", smoke)
    items = devtools / "smoke.d"
    items.mkdir()
    first = items / "10-first"
    first.write_text("#!/usr/bin/env bash\necho first ran\n", encoding="utf-8")
    first.chmod(0o755)

    missing = subprocess.run([smoke], capture_output=True, text=True, timeout=10)
    assert missing.returncode == 1
    assert "NN-new-plugin" in missing.stderr
    assert "first ran" not in missing.stdout

    selected = subprocess.run(
        [smoke, "--only", "first"], capture_output=True, text=True, timeout=10
    )
    assert selected.returncode == 0, selected.stderr
    assert "first ran" in selected.stdout

    second = items / "20-new-plugin"
    second.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    unusable = subprocess.run(
        [lib / "smoke-coverage"], capture_output=True, text=True, timeout=10
    )
    assert unusable.returncode == 1
    assert "non-executable check" in unusable.stderr
    second.chmod(0o755)
    usable = subprocess.run(
        [lib / "smoke-coverage"], capture_output=True, text=True, timeout=10
    )
    assert usable.returncode == 0, usable.stderr
