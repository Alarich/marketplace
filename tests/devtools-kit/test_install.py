"""devtools-kit install and status: they never harm what is there. The files they copy have no tests."""

import subprocess
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2] / "devtools-kit"


def status(repo):
    return subprocess.run(
        [str(PLUGIN / "bin/devtools-kit"), "status", str(repo.root)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_again_changes_nothing(repo):
    before = {p: p.read_bytes() for p in repo.root.rglob("*") if p.is_file()}
    assert repo.install().returncode == 0
    assert before == {p: p.read_bytes() for p in repo.root.rglob("*") if p.is_file()}
    assert status(repo).returncode == 0
    assert (repo.root / ".claude/skills/devtools/SKILL.md").is_file()


def test_own_files_stay(repo):
    repo.write("devtools/validate", "#!/bin/sh\n# mine\n", 0o755)
    repo.write(".agents/skills/devtools/SKILL.md", "mine\n")
    runner = repo.root / "devtools/lib/run_parts.py"
    runner.write_text("edited\n")
    result = repo.install()
    assert (
        result.returncode == 1
        and "left alone, edited: devtools/lib/run_parts.py" in result.stdout
    )
    assert runner.read_text() == "edited\n"
    assert "mine" in (repo.root / "devtools/validate").read_text()
    assert (repo.root / ".agents/skills/devtools/SKILL.md").read_text() == "mine\n"


def test_an_older_copy_is_updated(repo):
    import hashlib
    import json

    runner = repo.root / "devtools/lib/run_parts.py"
    runner.write_text("older\n")
    record = repo.root / "devtools/lib/kit.json"
    data = json.loads(record.read_text())
    data["files"]["devtools/lib/run_parts.py"] = hashlib.sha256(b"older\n").hexdigest()
    record.write_text(json.dumps(data))
    assert "outdated" in status(repo).stdout
    assert "updated: devtools/lib/run_parts.py" in repo.install().stdout
    assert repo.validate().returncode == 0


def test_file_from_before_the_kit_stays(repo):
    helper = repo.root / "devtools/help"
    helper.write_text("old\n")
    (repo.root / "devtools/lib/kit.json").unlink()
    assert "there before the kit" in repo.install().stdout
    assert helper.read_text() == "old\n"


def test_status_sees_a_stale_record_and_a_lost_mode(repo):
    import json

    record = repo.root / "devtools/lib/kit.json"
    data = json.loads(record.read_text())
    data["files"]["devtools/help"] = "0"
    record.write_text(json.dumps(data))
    (repo.root / "devtools/lib/run_parts.py").chmod(0o644)
    result = status(repo)
    assert result.returncode == 1 and result.stdout.count("not recorded") == 2
    assert repo.install().returncode == 0 and status(repo).returncode == 0


def test_a_link_in_place_of_a_file_is_not_written_through(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("mine\n")
    runner = repo.root / "devtools/lib/run_parts.py"
    runner.unlink()
    runner.symlink_to(outside)
    result = repo.install()
    assert result.returncode == 1
    assert "left alone, not a plain file: devtools/lib/run_parts.py" in result.stdout
    assert runner.is_symlink() and outside.read_text() == "mine\n"
    assert status(repo).returncode == 1


def test_the_home_folder_is_no_repository(tmp_path):
    import os

    for place in (tmp_path, tmp_path / "missing"):
        result = subprocess.run(
            [str(PLUGIN / "bin/devtools-kit"), "install", str(place)],
            env={**os.environ, "HOME": str(tmp_path)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 2
    assert list(tmp_path.iterdir()) == []
