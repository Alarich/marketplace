"""Installing never harms what is there, and the self-check notices what agents would miss."""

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


def test_help_lists_commands(repo):
    result = repo.run("devtools/help")
    assert (
        "devtools/validate " in result.stdout
        and "Check the repository." in result.stdout
    )
    assert repo.run("devtools/help", "--help").returncode == 0
    assert repo.run("devtools/help", "nope").returncode == 2


def test_self_check(repo):
    def faults():
        result = repo.validate("--only", "devtools")
        return "" if result.returncode == 0 else result.stdout

    assert faults() == ""
    # A command that ignores --help must not be started to find that out.
    repo.write(
        "devtools/deploy", '#!/bin/sh\n# Deploy.\ntouch "$PWD/deployed"\n', 0o755
    )
    found = faults()
    assert "devtools/deploy has no --help" in found
    assert "does not say when to use devtools/deploy" in found
    assert not (repo.root / "deployed").exists()
    (repo.root / "devtools/deploy").unlink()

    manual = repo.root / ".agents/skills/devtools/SKILL.md"
    text = manual.read_text()
    manual.write_text(text + "\nUse `devtools/gone` too.\n")
    assert "names devtools/gone, which does not exist" in faults()
    manual.write_text(text)

    repo.item("70-mutation")  # a check about something else
    assert faults() == ""
    repo.item("70-tests", "devtools/mutate --all")
    assert "never a part of validate" in faults()


def test_self_check_of_names(repo):
    def faults():
        return repo.validate("--only", "devtools").stdout

    manual = repo.root / ".agents/skills/devtools/SKILL.md"
    manual.write_text(
        manual.read_text()
        + "\n`devtools/lib/`, devtools/validate.d/ and devtools/help.\n"
    )
    assert "FAIL" not in faults()

    repo.write(
        "devtools/lib/allowed-skips.txt", "05-devtools: x\nother/05-devtools: x\n"
    )
    assert "names 05-devtools, which does not exist" in faults()
    (repo.root / "devtools/lib/allowed-skips.txt").unlink()

    repo.item("10-src", inputs="src/ lib/")
    repo.write("src/a")
    repo.commit()
    assert "10-src: no file matches its input lib/" in faults()
    assert "input src/" not in faults()


def test_a_parser_counts_as_help(repo):
    text = "#!/usr/bin/env python3\n# Pack.\nimport argparse\nargparse.ArgumentParser().parse_args()\n"
    repo.write("devtools/pack", text, 0o755)
    result = repo.validate("--only", "devtools").stdout
    assert "devtools/pack has no --help" not in result
    assert "does not say when to use devtools/pack" in result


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


def test_self_check_of_commands_and_items(repo):
    def faults():
        return repo.run("devtools/validate.d/05-devtools").stdout

    repo.write("devtools/stiff", "#!/bin/sh\n# Stiff.\n")
    repo.write("devtools/mute", "#!/bin/sh\nexit 0\n", 0o755)
    repo.write("devtools/broken", "#!/bin/sh\n# Broken --help.\nexit 1\n", 0o755)
    repo.write("devtools/lost.d/10-a", "#!/bin/sh\n# A.\n", 0o755)
    repo.write("devtools/validate.d/20-stiff", "#!/bin/sh\n# Stiff.\n")
    repo.write("devtools/validate.d/30-mute", "#!/bin/sh\nexit 0\n", 0o755)
    found = faults()
    for fault in (
        "devtools/stiff is not executable. Run: chmod +x devtools/stiff",
        "devtools/mute: line 2 must be a comment that says what it does",
        "devtools/broken --help must print its help and exit 0",
        "devtools/lost.d has no command devtools/lost",
        "devtools/validate.d/20-stiff is not executable",
        "devtools/validate.d/30-mute: line 2 must be a comment",
    ):
        assert fault in found
    (repo.root / ".agents/skills/devtools/SKILL.md").unlink()
    assert ".agents/skills/devtools/SKILL.md is missing" in faults()
