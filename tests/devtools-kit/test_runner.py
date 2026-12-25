"""The runner never reports a pass for something that did not run."""

import re
import signal
import subprocess
import time


def ran(result):
    return re.findall(r"^  ok    (\S+)", result.stdout, re.M)


def test_fresh_install_passes(repo):
    result = repo.validate()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "validate: ok, 1 of 1 passed" in result.stdout


def test_all_failures_are_listed_with_their_commands(repo):
    repo.item("10-one", "echo first; exit 3")
    repo.item("20-two")
    repo.item("30-three", "echo third; exit 1")
    result = repo.validate()
    assert result.returncode == 1
    assert "    first" in result.stdout and "    third" in result.stdout
    assert "FAILED, 2 of 4" in result.stdout
    assert (
        "devtools/validate --only 10-one\n  devtools/validate --only 30-three"
        in result.stdout
    )
    quick = repo.validate("--fail-fast")
    assert quick.returncode == 1 and "2 not started" in quick.stdout
    assert "third" not in quick.stdout


def test_passing_output_stays_in_the_log(repo):
    repo.item("10-one", "echo a lot of text")
    result = repo.validate()
    assert "a lot of text" not in result.stdout
    log = re.search(r"Full output: (\S+)", result.stdout).group(1)
    assert "a lot of text" in open(f"{log}/10-one.log").read()


def test_long_failure_shows_its_end(repo):
    repo.item("10-one", "seq 1 1000; exit 1")
    shown = repo.validate("--only", "one").stdout
    assert "850 earlier lines are in" in shown and "    1000\n" in shown
    assert "    100\n" not in shown


def test_only(repo):
    repo.item("10-one")
    repo.item("20-two")
    result = repo.validate("--only", "two")
    assert ran(result) == ["20-two"] and "Only a part ran" in result.stdout
    assert ran(repo.validate("--only", "20-two,10-one")) == ["10-one", "20-two"]


def test_wrong_use_runs_nothing(repo):
    repo.item("10-one", 'touch "$PWD/ran"')
    for args in (
        ["--only"],
        ["--only", "none"],
        ["--only", ""],
        ["--nope"],
        ["--changed", "--only", "one"],
        ["extra"],
        ["--from", "one"],
    ):
        result = repo.validate(*args)
        assert result.returncode == 2, args
        assert "Options:" in result.stderr and result.stdout == ""
    assert not (repo.root / "ran").exists()


def test_help_lists_items_and_runs_nothing(repo):
    repo.item("10-one", 'touch "$PWD/ran"')
    result = repo.validate("--help")
    assert result.returncode == 0 and "10-one" in result.stdout
    assert "Check 10-one." in result.stdout and "kind:" not in result.stdout
    assert not (repo.root / "ran").exists()


def test_unrunnable_item_fails(repo):
    repo.item("10-one").chmod(0o644)
    result = repo.validate()
    assert result.returncode == 1 and "chmod +x" in result.stderr


def test_missing_program_fails_with_the_install_command(repo):
    repo.item("10-one", needs="no-such-program (apt install it)")
    result = repo.validate()
    assert result.returncode == 1
    assert "no-such-program (apt install it)" in result.stdout


def test_skip_counts_only_when_it_is_allowed(repo):
    repo.item("10-one", "exit 77")
    assert repo.validate().returncode == 1
    repo.write("devtools/lib/allowed-skips.txt", "10-one: only on Linux\n")
    result = repo.validate()
    assert result.returncode == 0
    assert (
        "only on Linux" in result.stdout and "1 of 2 passed, 1 skipped" in result.stdout
    )


def test_time_limit_stops_the_item_and_what_it_started(repo):
    repo.item("10-one", 'sleep 50 & echo $! > "$PWD/pid"; wait', time_limit="1s")
    start = time.time()
    result = repo.validate()
    assert time.time() - start < 20
    assert result.returncode == 1 and "time limit of 1s" in result.stdout
    pid = (repo.root / "pid").read_text().strip()
    gone = subprocess.run(["kill", "-0", pid], capture_output=True, check=False)
    assert gone.returncode != 0


def test_neighbours_run_together_and_print_in_order(repo):
    # Each waits for the other's file, so they pass only when they run at the same time.
    wait = 'touch "$PWD/{0}"; for _ in $(seq 100); do [ -e "$PWD/{1}" ] && exit 0; sleep 0.1; done; exit 1'
    repo.item("10-one", wait.format("a", "b"), side_by_side="yes")
    repo.item("20-two", wait.format("b", "a"), side_by_side="yes")
    result = repo.validate(DEVTOOLS_JOBS="2")
    assert ran(result) == ["05-devtools", "10-one", "20-two"], result.stdout


def test_second_full_run_waits_and_part_runs_do_not(repo):
    repo.item("10-one", 'until [ -e "$PWD/go" ]; do sleep 0.05; done')
    repo.item("20-two")
    command = [str(repo.root / "devtools/validate")]
    first = subprocess.Popen(command, env=repo.env, stdout=subprocess.PIPE, text=True)
    first.stdout.readline()
    second = subprocess.Popen(command, env=repo.env, stdout=subprocess.PIPE, text=True)
    assert f"already going on here (process {first.pid}" in second.stdout.readline()
    assert repo.validate("--only", "two").returncode == 0
    (repo.root / "go").touch()
    first.communicate(timeout=30)
    second.communicate(timeout=30)
    assert first.returncode == second.returncode == 0


def test_interruption_stops_the_items(repo):
    repo.item("10-one", 'echo $$ > "$PWD/pid"; exec sleep 50')
    run = subprocess.Popen(
        [str(repo.root / "devtools/validate")], env=repo.env, stdout=subprocess.PIPE
    )
    pid = repo.root / "pid"
    while not pid.exists() or not pid.read_text().strip():
        time.sleep(0.05)
    run.send_signal(signal.SIGTERM)
    assert run.wait(timeout=10) == 143
    time.sleep(0.3)
    alive = subprocess.run(
        ["kill", "-0", pid.read_text().strip()], capture_output=True, check=False
    )
    assert alive.returncode != 0


def test_an_item_may_start_validate_itself(repo):
    repo.item("10-one", '[ -n "${INNER:-}" ] || INNER=1 devtools/validate')
    assert repo.validate().returncode == 0


def test_steps_stop_and_resume(repo):
    repo.write(
        "devtools/setup",
        "#!/usr/bin/env bash\n# Prepare.\n# kind: steps\n"
        'exec python3 "$(dirname "$0")/lib/run_parts.py" setup "$@"\n',
        0o755,
    )
    for name, body in (("10-a", "true"), ("20-b", "[ -e ok ]"), ("30-c", "true")):
        repo.write(
            f"devtools/setup.d/{name}",
            f"#!/usr/bin/env bash\n# {name}\n{body}\n",
            0o755,
        )
    result = repo.run("devtools/setup")
    assert result.returncode == 1 and "1 not started" in result.stdout
    assert "devtools/setup --from 20-b" in result.stdout
    (repo.root / "ok").touch()
    assert ran(repo.run("devtools/setup", "--from", "20-b")) == ["20-b", "30-c"]


def test_timings_and_log_rotation(repo):
    assert "has been measured yet" in repo.validate("--timings").stdout
    for _ in range(3):
        repo.validate()
    assert re.search(r"05-devtools +3 ", repo.validate("--timings").stdout)
    state = next((repo.root.parent / "state").glob("*/validate"))
    for number in range(30):
        (state / f"20200101-0000{number:02}-{2**22 + 1}").mkdir()
    repo.validate()
    assert len([path for path in state.iterdir() if path.is_dir()]) == 20


def test_logs_have_a_place_when_home_cannot_be_written(repo, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    result = repo.validate(
        DEVTOOLS_STATE=str(locked), XDG_STATE_HOME=str(locked), TMPDIR=str(tmp_path)
    )
    assert result.returncode == 0 and str(tmp_path / "devtools-") in result.stdout


def test_notes_of_passed_items_are_shown(repo):
    repo.item("10-a", "echo quiet; echo 'x: warning: old data'; echo 'note: bump it'")
    out = repo.validate("--only", "a").stdout
    assert "x: warning: old data" in out and "note: bump it" in out
    assert "quiet" not in out
    repo.item("10-a", 'for i in $(seq 30); do echo "warning: $i"; done')
    out = repo.validate("--only", "a").stdout
    assert out.count("warning:") == 10 and "... 20 more are in" in out


def test_a_skip_can_be_allowed_for_one_command(repo):
    repo.item("10-a", "exit 77")
    repo.write("devtools/lib/allowed-skips.txt", "smoke/10-a: no\n")
    assert repo.validate("--only", "a").returncode == 1
    repo.write("devtools/lib/allowed-skips.txt", "validate/10-a: not here\n")
    result = repo.validate("--only", "a")
    assert result.returncode == 0 and "skip  10-a: not here" in result.stdout


def test_an_own_option_is_in_the_help(repo):
    entry = repo.root / "devtools/validate"
    entry.write_text(
        entry.read_text().replace(
            "# kind: checks", "# kind: checks\n# option: --plugin NAME  one plugin"
        )
    )
    out = repo.validate("--help").stdout
    assert "\n  --plugin NAME  one plugin\n" in out and "option:" not in out


def test_logs_of_live_runs_are_kept(repo, tmp_path):
    import os

    repo.item("10-a")
    repo.validate("--only", "a")
    (folder,) = (tmp_path / "state").glob("*/validate")
    live = folder / f"20000101-000000-{os.getpid()}"
    live.mkdir()
    dead = [folder / f"20000102-0000{n:02}-{2**22 + n + 1}" for n in range(25)]
    for path in dead:
        path.mkdir()
    repo.validate("--only", "a")
    assert live.is_dir() and not dead[0].exists() and dead[-1].exists()


def test_no_items_and_a_dangling_link_are_faults(repo):
    link = repo.root / "devtools/validate.d/10-gone"
    link.symlink_to("nowhere")
    result = repo.validate()
    assert result.returncode == 1 and "10-gone is not executable" in result.stderr
    link.unlink()
    (repo.root / "devtools/validate.d/05-devtools").unlink()
    result = repo.validate()
    assert result.returncode == 1 and "no items named NN-name" in result.stderr


def test_a_cut_off_pipe_is_explained(repo):
    repo.item("10-a", "sleep 0.3")
    result = subprocess.run(
        ["bash", "-c", "set -o pipefail; devtools/validate | true"],
        cwd=repo.root,
        env=repo.env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1 and "a pipe cut off its output" in result.stderr
    assert "Traceback" not in result.stderr


def test_an_item_does_not_run_after_a_failed_one_it_needs(repo):
    repo.item("20-build", "exit 1")
    repo.item("30-use", "touch used", after="2*")
    repo.item("40-use", "touch used", after="30-use")
    repo.item("50-own", "true")
    result = repo.validate()
    assert result.returncode == 1 and not (repo.root / "used").exists()
    assert "not run  30-use, because 20-build failed" in result.stdout
    assert "not run  40-use, because 30-use failed" in result.stdout
    assert "ok    50-own" in result.stdout
    assert "FAILED, 1 of 5, 2 not run after them" in result.stdout
    assert "--only 30-use" not in result.stdout


def test_an_interrupt_ends_items_that_ignore_it(repo, tmp_path):
    mark = tmp_path / "pid"
    repo.item(
        "10-stubborn", f"trap '' TERM; echo $$ >{mark}; while :; do sleep 0.1; done"
    )
    process = subprocess.Popen(
        [str(repo.root / "devtools/validate")], env=repo.env, stdout=subprocess.DEVNULL
    )
    while not (mark.exists() and mark.read_text().strip()):
        time.sleep(0.02)
    process.send_signal(signal.SIGTERM)
    assert process.wait(20) == 128 + signal.SIGTERM
    import os

    try:
        os.kill(int(mark.read_text()), 0)
        raise AssertionError("the item still runs")
    except ProcessLookupError:
        pass


def test_the_lock_survives_a_replaced_command(repo):
    repo.item("10-slow", "sleep 1.5")
    first = subprocess.Popen(
        [str(repo.root / "devtools/validate")], env=repo.env, stdout=subprocess.DEVNULL
    )
    time.sleep(0.5)
    entry = repo.root / "devtools/validate"
    text = entry.read_text()
    entry.unlink()
    repo.write("devtools/validate", text, 0o755)
    second = repo.validate()
    assert "waiting for the full run" in second.stdout and second.returncode == 0
    assert first.wait() == 0


def test_nothing_starts_after_an_interrupt(repo, tmp_path):
    ready = tmp_path / "ready"
    late = tmp_path / "late"
    repo.item(
        "10-stubborn",
        f"trap '' TERM; touch {ready}; while :; do sleep 0.1; done",
        side_by_side="yes",
    )
    repo.item("11-quick", "sleep 30", side_by_side="yes")
    repo.item("12-late", f"touch {late}", side_by_side="yes")
    (repo.root / "devtools/validate.d/05-devtools").unlink()
    process = subprocess.Popen(
        [str(repo.root / "devtools/validate")],
        env={**repo.env, "DEVTOOLS_JOBS": "2"},
        stdout=subprocess.DEVNULL,
    )
    while not ready.exists():
        time.sleep(0.02)
    time.sleep(0.3)
    process.send_signal(signal.SIGTERM)
    assert process.wait(20) == 128 + signal.SIGTERM
    assert not late.exists()
