from __future__ import annotations

import gzip
import json
import os
import re
import runpy
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEVTOOLS = ROOT / "devtools"
VALIDATE = DEVTOOLS / "validate"
COMMANDS = ("validate", "build", "pi-pii-review")


def test_repository_commands_use_devtools_only():
    assert not (ROOT / "bin").exists()
    for path in [
        ROOT / "AGENTS.md",
        *ROOT.glob("*/README.md"),
        *ROOT.glob("*/skills/**/*.md"),
        *ROOT.glob(".github/workflows/*.yml"),
        *ROOT.glob(".githooks/*"),
    ]:
        if path.is_file():
            assert "bin/validate" not in path.read_text(), path


def run(argv, cwd=ROOT, **kwargs):
    return subprocess.run(
        [str(a) for a in argv],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
        timeout=120,
        **kwargs,
    )


def item_names(command):
    return sorted(
        p.name for p in (DEVTOOLS / f"{command}.d").iterdir() if p.name[:2].isdigit()
    )


@pytest.mark.parametrize("command", COMMANDS)
def test_help_exits_zero_and_lists_items_from_the_folder(command):
    result = run([DEVTOOLS / command, "--help"])
    assert result.returncode == 0, result.stderr
    assert f"Usage: devtools/{command}" in result.stdout
    assert "Exit:" in result.stdout
    for name in item_names(command):
        assert name in result.stdout


@pytest.mark.parametrize("command", COMMANDS)
def test_misuse_prints_help_on_stderr_and_exits_two(command):
    result = run([DEVTOOLS / command, "--no-such-option"])
    assert result.returncode == 2
    assert result.stdout == ""
    assert "unexpected" in result.stderr or "unknown" in result.stderr
    assert f"Usage: devtools/{command}" in result.stderr


def test_validate_only_rejects_unknown_item_with_help():
    result = run([VALIDATE, "--only", "no-such-item"])
    assert result.returncode == 2
    assert "no item named 'no-such-item'" in result.stderr
    assert "Usage: devtools/validate" in result.stderr


def test_validate_only_runs_one_item():
    result = run([VALIDATE, "--only", "plugin-shared-helpers"])
    assert result.returncode == 0, result.stderr
    assert "shared-helper copies" in result.stdout
    assert "==> public-audit" not in result.stdout
    assert "validate: ok (1 selected item(s) passed" in result.stdout


@pytest.fixture
def validate_tree(tmp_path):
    """Provide validation items that record their selection without running checks."""
    devtools = tmp_path / "devtools"
    shutil.copytree(
        DEVTOOLS / "lib", devtools / "lib", ignore=shutil.ignore_patterns("__pycache__")
    )
    shutil.copy2(VALIDATE, devtools / "validate")
    shutil.copytree(ROOT / ".claude-plugin", tmp_path / ".claude-plugin")
    for folder in ("aiusage", "html-report"):
        (tmp_path / folder).mkdir()
    # Keep the fixture marketplace limited to the two synthetic source folders.
    marketplace = tmp_path / ".claude-plugin" / "marketplace.json"
    manifest = json.loads(marketplace.read_text())
    manifest["plugins"] = [
        entry for entry in manifest["plugins"] if entry["name"] in {"aiusage", "report"}
    ]
    marketplace.write_text(json.dumps(manifest))
    parts = devtools / "validate.d"
    parts.mkdir()
    for name in item_names("validate"):
        item = parts / name
        item.write_text(
            '#!/usr/bin/env bash\nprintf "%s %s\\n" "${0##*/}" "${VALIDATE_PLUGIN_FOLDER:-all}"\n'
        )
        item.chmod(0o755)
    return devtools / "validate"


@pytest.mark.parametrize("keep_going", [False, True])
def test_validation_failure_still_fails_advisory_run(validate_tree, keep_going):
    first = validate_tree.parent / "validate.d/10-public-audit"
    first.write_text("#!/usr/bin/env bash\nexit 1\n")
    args = [validate_tree]
    if keep_going:
        args.append("--keep-going")
    result = run(
        [*args, "--only", "public-audit", "--only", "gitleaks"],
        cwd=validate_tree.parents[1],
    )
    assert result.returncode == 1
    assert "10-public-audit" in result.stderr
    assert ("12-gitleaks all" in result.stdout) == keep_going


@pytest.mark.parametrize(
    ("selection", "folder"),
    [("report", "html-report"), ("html-report", "html-report"), ("aiusage", "aiusage")],
)
def test_validate_plugin_selects_its_checks(validate_tree, selection, folder):
    result = run([validate_tree, "--plugin", selection])
    assert result.returncode == 0, result.stderr
    assert f"16-plugin-manifests {folder}" in result.stdout
    assert f"80-pytest {folder}" in result.stdout
    assert f"85-plugin-suites {folder}" in result.stdout
    smoke_items = [line for line in result.stdout.splitlines() if "-smoke-" in line]
    assert smoke_items == (["61-smoke-aiusage aiusage"] if folder == "aiusage" else [])


@pytest.mark.parametrize(
    "arguments",
    [
        ("--plugin", "missing"),
        ("--plugin",),
        ("--plugin", "report", "--only", "pytest"),
    ],
)
def test_validate_plugin_rejects_misuse(arguments):
    result = run([VALIDATE, *arguments])
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "Usage: devtools/validate" in result.stderr


@pytest.fixture
def changed_tree(validate_tree):
    """A committed main branch, and a branch whose items print the selection."""
    root = validate_tree.parents[1]
    for name in ("80-pytest", "85-plugin-suites"):
        item = root / "devtools/validate.d" / name
        item.write_text(
            "#!/usr/bin/env bash\n"
            'echo "${0##*/}:" ${VALIDATE_CHANGED_FOLDERS-everything}\n'
        )
    (root / "docs").mkdir()
    (root / "docs/guide.md").write_text("guide\n")
    (root / "aiusage/tool.py").write_text("")
    (root / "html-report/page.py").write_text("")
    config = root / "empty-git-config"
    config.touch()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    def git(*args):
        identity = ["-c", "user.name=Example", "-c", "user.email=dev@example.com"]
        result = run(["git", *identity, *args], cwd=root, env=env)
        assert result.returncode == 0, result.stderr

    git("init", "-q")
    git("checkout", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "start")
    git("checkout", "-q", "-b", "work")
    return root, git, lambda: run([validate_tree, "--changed"], cwd=root, env=env)


@pytest.mark.parametrize(
    ("name", "folders"),
    [
        ("aiusage/tool.py", " aiusage"),
        ("tests/html-report/test_new.py", " html-report"),
        ("docs/guide.md", ""),
        ("AGENTS.md", ""),
        ("lib/helper.py", " aiusage html-report"),
        ("tests/fixtures/new.json", " aiusage html-report"),
    ],
)
@pytest.mark.parametrize("commit", [False, True])
def test_validate_changed_selects_affected_plugins(changed_tree, name, folders, commit):
    root, git, validate = changed_tree
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text("changed\n")
    if commit:
        git("add", "-A")
        git("commit", "-q", "-m", "change")
    result = validate()
    assert result.returncode == 0, result.stderr
    assert f"80-pytest:{folders}\n" in result.stdout
    assert f"85-plugin-suites:{folders}\n" in result.stdout
    # Every item still runs, and the last line does not pass for the full gate.
    assert "10-public-audit all" in result.stdout
    last = result.stdout.splitlines()[-1]
    assert last.startswith(f"validate: ok ({len(item_names('validate'))} items passed;")
    assert "run 'devtools/validate' in full" in last


def test_validate_changed_counts_deleted_and_moved_files(changed_tree):
    root, git, validate = changed_tree
    git("mv", "aiusage/tool.py", "docs/tool.md")
    (root / "html-report/page.py").unlink()
    assert "80-pytest: aiusage html-report\n" in validate().stdout


def test_validate_changed_tests_everything_without_a_base(changed_tree):
    _, git, validate = changed_tree
    git("branch", "-D", "main")
    result = validate()
    assert "80-pytest: aiusage html-report\n" in result.stdout
    assert "no base to compare with" in result.stderr


@pytest.mark.parametrize("other", [("--plugin", "aiusage"), ("--only", "pytest")])
def test_validate_changed_rejects_other_selections(other):
    result = run([VALIDATE, "--changed", *other])
    assert result.returncode == 2
    assert "--changed chooses the tests itself" in result.stderr


def test_changed_plugins_lists_every_plugin_that_tests_use(monkeypatch):
    monkeypatch.syspath_prepend(str(DEVTOOLS / "lib"))
    path = DEVTOOLS / "lib" / "changed-plugins.py"
    used_by = runpy.run_path(str(path))["USED_BY"]
    folders = {
        entry["source"][2:]
        for entry in json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())[
            "plugins"
        ]
    }
    assert set(used_by).union(*used_by.values()) <= folders
    for folder in folders:
        for file in (ROOT / "tests" / folder).rglob("*"):
            if file.suffix not in {".py", ".sh", ".bats", ".cjs", ".js"}:
                continue
            text = file.read_text(encoding="utf-8")
            for other in folders - {folder}:
                if re.search(rf'ROOT(\}}?/| / "){re.escape(other)}\b', text):
                    assert folder in used_by.get(other, set()), (
                        f"{file.relative_to(ROOT)} uses {other}: add it to USED_BY"
                    )


def test_plugin_suites_requires_each_marketplace_plugin_to_have_tests(validate_tree):
    root = validate_tree.parents[1]
    suite_check = root / "devtools" / "validate.d" / "85-plugin-suites"
    shutil.copy2(DEVTOOLS / "validate.d" / "85-plugin-suites", suite_check)
    suite = root / "tests" / "aiusage" / "test_accounting.py"
    suite.parent.mkdir(parents=True)
    suite.touch()

    result = run([suite_check], cwd=root)
    assert result.returncode == 1
    assert "html-report: missing test suite in tests/html-report" in result.stderr
    assert "aiusage:" not in result.stderr


def fake_command(tmp_path):
    """A devtools tree with run-parts and a demo command of three items."""
    lib = tmp_path / "devtools" / "lib"
    lib.mkdir(parents=True)
    shutil.copy2(DEVTOOLS / "lib" / "run-parts", lib / "run-parts")
    parts = tmp_path / "devtools" / "demo.d"
    parts.mkdir()
    for name, body in (
        ("10-first", "echo first ran"),
        ("20-broken", "echo broken ran; exit 3"),
        ("30-last", "echo last ran"),
    ):
        item = parts / name
        item.write_text(f"#!/usr/bin/env bash\n# The {name} item.\n{body}\n")
        item.chmod(0o755)
    return lib / "run-parts"


def test_run_parts_lists_items_with_descriptions(tmp_path):
    result = run([fake_command(tmp_path), "--list", "demo"])
    assert result.returncode == 0, result.stderr
    assert "10-first" in result.stdout
    assert "The 20-broken item." in result.stdout


def test_run_parts_stops_at_failure_and_names_the_rerun_command(tmp_path):
    result = run([fake_command(tmp_path), "demo"])
    assert result.returncode == 1
    assert "last ran" not in result.stdout
    assert "FAILED at 20-broken (exit 3)" in result.stderr
    assert "devtools/demo --only 20-broken" in result.stderr


def test_run_parts_only_runs_selected_items(tmp_path):
    result = run([fake_command(tmp_path), "--only", "last", "demo"])
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "last ran"
    assert "first ran" not in result.stdout
    assert "demo: ok (1 selected item(s) passed" in result.stdout


def test_run_parts_misuse_prints_usage(tmp_path):
    result = run([fake_command(tmp_path)])
    assert result.returncode == 2
    assert "usage: devtools/lib/run-parts" in result.stderr


def shared_helper_copies():
    text = (DEVTOOLS / "lib" / "shared-helpers.txt").read_text(encoding="utf-8")
    pairs = []
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            src, arrow, dst = line.split()
            assert arrow == "->"
            pairs.append((src, dst))
    return pairs


@pytest.fixture
def build_tree(tmp_path):
    """A copy of what devtools/build reads and writes, so drift stays in tmp."""
    (tmp_path / "devtools").mkdir()
    shutil.copy2(DEVTOOLS / "build", tmp_path / "devtools" / "build")
    shutil.copytree(DEVTOOLS / "build.d", tmp_path / "devtools" / "build.d")
    shutil.copytree(DEVTOOLS / "lib", tmp_path / "devtools" / "lib")
    shutil.copytree(ROOT / "lib", tmp_path / "lib")
    for _, dst in shared_helper_copies():
        (tmp_path / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / dst, tmp_path / dst)
    return tmp_path


def test_build_check_passes_on_current_copies(build_tree):
    result = run([build_tree / "devtools" / "build", "--check"], cwd=build_tree)
    assert result.returncode == 0, result.stderr
    assert "build: ok" in result.stdout


def test_build_check_flags_a_drifted_copy_and_build_repairs_it(build_tree):
    src, dst = shared_helper_copies()[0]
    (build_tree / dst).write_text("drifted\n", encoding="utf-8")
    build = build_tree / "devtools" / "build"

    result = run([build, "--check"], cwd=build_tree)
    assert result.returncode == 1
    assert f"{dst} differs from {src}" in result.stderr
    assert "run devtools/build" in result.stderr
    assert (build_tree / dst).read_text(encoding="utf-8") == "drifted\n"

    result = run([build], cwd=build_tree)
    assert result.returncode == 0, result.stderr
    assert f"copied {src} -> 1 of" in result.stdout
    assert (build_tree / dst).read_bytes() == (build_tree / src).read_bytes()
    assert run([build, "--check"], cwd=build_tree).returncode == 0


def test_build_check_ignores_claude_worktrees(build_tree):
    src, _ = shared_helper_copies()[0]
    copy = build_tree / ".claude/worktrees/x/lib" / Path(src).name
    copy.parent.mkdir(parents=True)
    shutil.copy2(build_tree / src, copy)
    result = run([build_tree / "devtools" / "build", "--check"], cwd=build_tree)
    assert result.returncode == 0, result.stderr


def test_build_check_flags_an_unlisted_copy(build_tree):
    src, _ = shared_helper_copies()[0]
    stray = build_tree / "new-plugin" / "lib" / Path(src).name
    stray.parent.mkdir(parents=True)
    shutil.copy2(build_tree / src, stray)
    result = run([build_tree / "devtools" / "build", "--check"], cwd=build_tree)
    assert result.returncode == 1
    assert "unlisted copy new-plugin/lib/" in result.stderr
    assert "shared-helpers.txt" in result.stderr


def test_validate_rejects_non_executable_numbered_check(validate_tree):
    check = validate_tree.parent / "validate.d" / "99-temp-non-executable-test"
    check.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    check.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
    env = {**os.environ, "VALIDATE_STOP_AFTER_EXEC_CHECK": "1"}
    result = run([validate_tree], env=env)
    assert result.returncode == 1
    assert "non-executable check" in result.stderr


def test_run_parts_rejects_dangling_item(tmp_path):
    runner = fake_command(tmp_path)
    (tmp_path / "devtools/demo.d/40-dangling").symlink_to("missing")
    result = run([runner, "--check-only", "demo"])
    assert result.returncode == 1
    assert "40-dangling" in result.stderr


def test_run_parts_orders_and_deduplicates_selected_items(tmp_path):
    runner = fake_command(tmp_path)
    result = run(
        [runner, "--only", "last", "--only", "10-first", "--only", "first", "demo"]
    )
    assert result.returncode == 0
    assert result.stdout.splitlines()[:2] == ["first ran", "last ran"]


def test_validate_rejects_regex_selection_before_cleanup(validate_tree):
    cache = validate_tree.parent.parent / "__pycache__"
    cache.mkdir()
    result = run([validate_tree, "--only", ".*"])
    assert result.returncode == 2
    assert cache.is_dir()


def test_validate_exec_check_can_pass_without_running_all_checks():
    env = dict(os.environ)
    env["VALIDATE_STOP_AFTER_EXEC_CHECK"] = "1"
    result = subprocess.run(
        [str(VALIDATE)],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0


def test_public_audit_fixture_mode_rejects_forbidden_content():
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    result = subprocess.run(
        [str(audit), "--fixture", "synthetic-hostname"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert "synthetic-hostname" in result.stderr


def test_public_audit_fixture_mode_rejects_forbidden_file_class():
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    result = subprocess.run(
        [str(audit), "--fixture", "synthetic-file-class"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert "forbidden-file-class" in result.stderr


def test_public_audit_git_scope_ignores_private_runtime_dirs(tmp_path):
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text("private/\ndata/\n", encoding="utf-8")
    (tmp_path / "private").mkdir()
    synthetic_host = "private" + "-host-01"
    (tmp_path / "private" / "leak.txt").write_text(
        synthetic_host + "\n", encoding="utf-8"
    )
    result = subprocess.run(
        [str(audit), "--root", str(tmp_path)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    (tmp_path / "public.txt").write_text(synthetic_host + "\n", encoding="utf-8")
    result = subprocess.run(
        [str(audit), "--root", str(tmp_path)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert "synthetic-hostname" in result.stderr


def test_public_audit_allows_the_openspec_config(tmp_path):
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    assert run(["git", "init"], cwd=tmp_path).returncode == 0
    (tmp_path / "openspec").mkdir()
    (tmp_path / "openspec" / "config.yaml").write_text("schema: x\n", encoding="utf-8")
    assert run(["git", "add", "."], cwd=tmp_path).returncode == 0
    assert run([audit, "--root", tmp_path], cwd=tmp_path).returncode == 0


@pytest.mark.parametrize(
    ("name", "rule"),
    [
        ("private/config.example.txt", "tracked-private-config"),
        ("openspec/project.md", "tracked-openspec-artifact"),
        ("openspec/nested change.md", "tracked-openspec-artifact"),
    ],
)
def test_public_audit_rejects_force_tracked_ignored_private_file(tmp_path, name, rule):
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    assert run(["git", "init"], cwd=tmp_path).returncode == 0
    (tmp_path / ".gitignore").write_text("private/\n/openspec/\n", encoding="utf-8")
    leak = tmp_path / name
    leak.parent.mkdir()
    leak.write_text("synthetic private config\n", encoding="utf-8")
    assert run([audit, "--root", tmp_path], cwd=tmp_path).returncode == 0
    assert run(["git", "add", "-f", leak], cwd=tmp_path).returncode == 0

    result = run([audit, "--root", tmp_path], cwd=tmp_path)

    assert result.returncode == 1
    assert f"rule: {rule}; path: {name}" in result.stderr


@pytest.mark.parametrize(
    ("fixture_dir", "allowed"),
    [
        ("tests/fixtures", True),
        ("tests/html-report/fixtures", True),
        ("tests/not-a-plugin/fixtures", False),
        ("html-report/tests/fixtures", False),
    ],
)
def test_public_audit_limits_fixture_exception(tmp_path, fixture_dir, allowed):
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    assert run(["git", "init"], cwd=tmp_path).returncode == 0
    fixture = tmp_path / fixture_dir / "logs" / "session.jsonl"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("{}\n", encoding="utf-8")
    assert run(["git", "add", fixture], cwd=tmp_path).returncode == 0

    result = run([audit, "--root", tmp_path], cwd=tmp_path)

    if allowed:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode == 1
        assert "tracked-runtime-logs" in result.stderr
        assert "forbidden-file-class" in result.stderr


def test_public_audit_scans_gzipped_fixture_content(tmp_path):
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    fixture_dir = tmp_path / "tests" / "fixtures"
    fixture_dir.mkdir(parents=True)
    with gzip.open(fixture_dir / "session.jsonl.gz", "wt", encoding="utf-8") as handle:
        handle.write("private" + "-host-01\n")

    result = subprocess.run(
        [str(audit), "--root", str(tmp_path)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 1
    assert "synthetic-hostname" in result.stderr


@pytest.mark.parametrize("rule", ["real-home-path", "real-email-address"])
def test_public_audit_builtin_rules_reject_real_looking_values(rule):
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    result = run([audit, "--fixture", rule])
    assert result.returncode == 1
    assert f"rule: {rule};" in result.stderr


def test_public_audit_builtin_rules_allow_synthetic_values(tmp_path, monkeypatch):
    # The commit hook sets this while it validates the staged tree.
    monkeypatch.delenv("PUBLIC_AUDIT_FORBIDDEN_CONFIG", raising=False)
    audit = ROOT / "devtools" / "validate.d" / "10-public-audit"
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "ok.txt").write_text(
        "/home/user/x /Users/example/y /home/u/z\n"
        "noreply@anthropic.com git@github.com dev@example.com a@b.invalid\n"
        "review@ai-dev-tools pkg@1.2.3\n",
        encoding="utf-8",
    )
    result = run([audit, "--root", tmp_path], cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "no .private/public-audit-forbidden.json" in result.stdout


def test_python_discovery_skips_pipes_and_test_runtime_state(tmp_path):
    lib = tmp_path / "devtools/lib"
    shutil.copytree(DEVTOOLS / "lib", lib)
    market = tmp_path / ".claude-plugin"
    market.mkdir()
    (market / "marketplace.json").write_text('{"plugins":[]}')
    tests = tmp_path / "tests"
    runtime = tests / ".run"
    runtime.mkdir(parents=True)
    (runtime / "temporary.py").touch()
    (tests / "real.py").touch()
    os.mkfifo(tests / "dead-pty")
    os.mkfifo(tests / "stream.py")
    result = subprocess.run(
        [lib / "python-files"], cwd=tmp_path, capture_output=True, timeout=5, check=True
    )
    paths = result.stdout.split(b"\0")
    assert b"tests/real.py" in paths
    assert b"tests/.run/temporary.py" not in paths
    assert b"tests/stream.py" not in paths


def write_executable(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body + "\n")
    path.chmod(0o755)
    return path


def test_build_fails_when_find_cannot_finish(build_tree, monkeypatch):
    fake_dir = build_tree / "fake"
    write_executable(fake_dir / "find", 'echo "fixture scan failed" >&2; exit 2')
    monkeypatch.setenv("PATH", f"{fake_dir}{os.pathsep}{os.environ['PATH']}")
    result = run([build_tree / "devtools/build", "--check"], cwd=build_tree)
    assert result.returncode == 1
    assert "fixture scan failed" in result.stderr
    assert "every shared-helper copy" not in result.stdout


@pytest.mark.parametrize(
    "item", ["20-ruff-lint", "30-ruff-format", "50-python-compile"]
)
def test_python_checks_fail_when_listing_is_partial(validate_tree, item, monkeypatch):
    checkout = validate_tree.parents[1]
    check = validate_tree.parent / "validate.d" / item
    shutil.copy2(DEVTOOLS / "validate.d" / item, check)
    write_executable(
        validate_tree.parent / "lib/python-files", "printf 'synthetic.py\\0'; exit 2"
    )
    fake_dir = checkout / "fake"
    write_executable(fake_dir / "ruff", "exit 0")
    monkeypatch.setenv("PATH", f"{fake_dir}{os.pathsep}{os.environ['PATH']}")
    assert run([check], cwd=checkout).returncode == 2


def test_claude_launch_failure_has_no_traceback(validate_tree, monkeypatch):
    fake_dir = validate_tree.parents[1] / "fake"
    command = write_executable(fake_dir / "claude", "exit 0")
    command.write_text("#!/nonexistent/example-interpreter\n")
    monkeypatch.setenv("PATH", f"{fake_dir}{os.pathsep}{os.environ['PATH']}")
    check = validate_tree.parent / "validate.d/16-plugin-claude-validate"
    shutil.copy2(DEVTOOLS / "validate.d" / check.name, check)
    result = run([check])
    assert result.returncode == 1
    assert "cannot launch claude plugin validate" in result.stderr
    assert "Traceback" not in result.stderr


def test_manifest_array_fails_object_validation(validate_tree):
    folder = validate_tree.parents[1] / "aiusage" / ".claude-plugin"
    folder.mkdir()
    (folder / "plugin.json").write_text("[]")
    check = validate_tree.parent / "validate.d/16-plugin-manifests"
    shutil.copy2(DEVTOOLS / "validate.d" / check.name, check)
    result = run([check])
    assert result.returncode == 1
    assert "aiusage: plugin.json must be a JSON object" in result.stderr


def test_setup_check_fails_on_nonstartup_event(validate_tree):
    folder = validate_tree.parents[1] / "aiusage" / "hooks"
    write_executable(folder / "setup-check", "exit 0")
    (folder / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": '"${CLAUDE_PLUGIN_ROOT}"/hooks/setup-check aiusage',
                                }
                            ]
                        }
                    ]
                }
            }
        )
    )
    check = validate_tree.parent / "validate.d/16-plugin-hooks"
    shutil.copy2(DEVTOOLS / "validate.d" / check.name, check)
    result = run([check])
    assert result.returncode == 1
    assert "setup-check is wired to Stop" in result.stderr


@pytest.mark.parametrize(
    ("status", "message"),
    [(1, "scanner failed"), (23, "a secret-like value")],
)
def test_gitleaks_distinguishes_scan_failure(
    validate_tree, monkeypatch, status, message
):
    checkout = validate_tree.parents[1]
    fake_dir = checkout / "fake"
    write_executable(
        fake_dir / "gitleaks",
        f'if [[ "$1" == version ]]; then echo 8.30.0; else exit {status}; fi',
    )
    monkeypatch.setenv("PATH", f"{fake_dir}{os.pathsep}{os.environ['PATH']}")
    assert run(["git", "init"], cwd=checkout).returncode == 0
    check = validate_tree.parent / "validate.d/12-gitleaks"
    shutil.copy2(DEVTOOLS / "validate.d" / check.name, check)
    result = run([check])
    assert result.returncode == 1
    assert message in result.stderr


def test_python_file_listing_reports_walk_errors(validate_tree):
    script = validate_tree.parent / "lib/python-files"
    result = run(
        [
            "python3",
            "-c",
            """
import os
import runpy
import sys
from pathlib import Path
script = Path(sys.argv[1])
sys.path.insert(0, str(script.parent))
def fail_walk(path, *, onerror):
    onerror(PermissionError("synthetic traversal failure"))
os.walk = fail_walk
runpy.run_path(str(script), run_name="__main__")
""",
            script,
        ],
        cwd=validate_tree.parents[1],
    )
    assert result.returncode == 1
    assert "synthetic traversal failure" in result.stderr


def test_targeted_validation_skips_unselected_broken_items(validate_tree):
    broken = validate_tree.parent / "validate.d/12-gitleaks"
    broken.chmod(0o644)
    result = run([validate_tree, "--only", "public-audit"])
    assert result.returncode == 0, result.stderr
    assert "10-public-audit" in result.stdout
    result = run([validate_tree, "--only", "gitleaks"])
    assert result.returncode == 1
    assert "non-executable check" in result.stderr


def test_build_repairs_lost_executable_mode(build_tree):
    _, dst = next(
        pair for pair in shared_helper_copies() if pair[0] == "lib/setup-check"
    )
    copy = build_tree / dst
    copy.chmod(0o644)
    build = build_tree / "devtools/build"
    assert run([build, "--check"], cwd=build_tree).returncode == 1
    assert run([build], cwd=build_tree).returncode == 0
    assert copy.stat().st_mode & 0o111


def test_compile_leaves_existing_caches_intact(validate_tree):
    checkout = validate_tree.parents[1]
    cache = checkout / ".venv/lib/__pycache__"
    cache.mkdir(parents=True)
    (cache / "existing.pyc").touch()
    check = validate_tree.parent / "validate.d/50-python-compile"
    shutil.copy2(DEVTOOLS / "validate.d" / check.name, check)
    result = run([validate_tree, "--only", "python-compile"])
    assert result.returncode == 0, result.stderr
    assert (cache / "existing.pyc").is_file()
    assert list(checkout.rglob("*.pyc")) == [cache / "existing.pyc"]


def test_plugin_listing_keeps_nested_paths_and_rejects_bad_names(validate_tree):
    checkout = validate_tree.parents[1]
    manifest = checkout / ".claude-plugin/marketplace.json"
    (checkout / "plugins/widget").mkdir(parents=True)
    entry = {"name": "widget", "source": "./plugins/widget"}
    manifest.write_text(json.dumps({"plugins": [entry]}))
    helper = validate_tree.parent / "lib/validate-plugins.py"
    assert run(["python3", helper]).stdout == "plugins/widget\n"
    assert run(["python3", helper, "widget"]).stdout == "plugins/widget\n"
    entry["name"] = ["widget"]
    manifest.write_text(json.dumps({"plugins": [entry]}))
    result = run(["python3", helper, "widget"])
    assert result.returncode == 1
    assert "name must be a nonempty string" in result.stderr
    assert "Traceback" not in result.stderr


def test_config_reference_requires_rendered_setup_heading(tmp_path):
    import runpy

    checker = runpy.run_path(str(DEVTOOLS / "validate.d/16-plugin-config"))
    doc = tmp_path / "skills/example/references/configuration.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("```md\n## Ask at setup\n```\n\n```json\n{}\n```\n")
    errors = []
    checker["check_reference"]("example", tmp_path, errors)
    assert len(errors) == 1
    assert "no '## Ask at setup' heading" in errors[0]


def test_config_reference_ignores_a_literal_json_fence(tmp_path):
    import runpy

    checker = runpy.run_path(str(DEVTOOLS / "validate.d/16-plugin-config"))
    doc = tmp_path / "skills/example/references/configuration.md"
    doc.parent.mkdir(parents=True)
    literal = "## Ask at setup\n\n````md\n```json\n{}\n```\n````\n"
    doc.write_text(literal)
    errors = []
    checker["check_reference"]("example", tmp_path, errors)
    assert len(errors) == 1
    assert "no ```json worked example" in errors[0]

    doc.write_text(literal + "\n```json\n{}\n```\n")
    errors = []
    checker["check_reference"]("example", tmp_path, errors)
    assert errors == []


@pytest.mark.parametrize(
    ("plugin", "commands", "diagnostic"),
    [
        (
            "aiusage",
            ['bash "${CLAUDE_PLUGIN_ROOT}"/hooks/setup-check aiusage'],
            "must not run setup-check",
        ),
        (
            "aiusage",
            ["sh -c '\"${CLAUDE_PLUGIN_ROOT}\"/hooks/setup-check aiusage'"],
            "must not run setup-check",
        ),
        (
            "skill-guard",
            [
                '"${CLAUDE_PLUGIN_ROOT}"/hooks/setup-check skill-guard',
                'bash "${CLAUDE_PLUGIN_ROOT}"/hooks/setup-check skill-guard',
            ],
            "needs one SessionStart hook",
        ),
    ],
)
def test_wrapped_setup_hook_is_checked(tmp_path, plugin, commands, diagnostic):
    import runpy

    checker = runpy.run_path(str(DEVTOOLS / "validate.d/16-plugin-hooks"))
    hooks = tmp_path / "hooks"
    write_executable(hooks / "setup-check", "exit 0")
    group = {
        "matcher": "startup",
        "hooks": [{"type": "command", "command": command} for command in commands],
    }
    (hooks / "hooks.json").write_text(json.dumps({"hooks": {"SessionStart": [group]}}))
    errors = []
    checker["check_hooks"](plugin, tmp_path, errors)
    assert len(errors) == 1
    assert diagnostic in errors[0]


def test_fully_quoted_setup_hook_counts_as_duplicate(tmp_path):
    import runpy

    checker = runpy.run_path(str(DEVTOOLS / "validate.d/16-plugin-hooks"))
    hooks = tmp_path / "hooks"
    write_executable(hooks / "setup-check", "exit 0")
    commands = [
        '"${CLAUDE_PLUGIN_ROOT}"/hooks/setup-check skill-guard',
        '"${CLAUDE_PLUGIN_ROOT}/hooks/setup-check" skill-guard',
    ]
    (hooks / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "startup",
                            "hooks": [
                                {"type": "command", "command": command}
                                for command in commands
                            ],
                        }
                    ],
                }
            }
        )
    )
    errors = []
    checker["check_hooks"]("skill-guard", tmp_path, errors)
    assert len(errors) == 1
    assert "needs one SessionStart hook" in errors[0]
