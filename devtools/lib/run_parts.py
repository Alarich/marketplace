#!/usr/bin/env python3
"""Run the numbered items of a devtools command. Commands call this file, people and agents call the commands.

devtools/<command> starts with a comment that is its help text, and hands over to this file. The items are the
executable files devtools/<command>.d/NN-name. A command is one of two kinds, named in a comment line:

  # kind: checks   every selected item runs, then all failures are listed (for validate)
  # kind: steps    items run in order and the first failure stops the rest; --from resumes there

A wrapper that handles an option of its own names it for the help text: # option: --plugin NAME   what it does

Lines that an item can have in its first comment, after its description on line 2:

  # inputs: src/ */docs/ *.toml  files it reads, for --changed. A name that ends in / is a folder, * spans folders,
                                 @name is a group from devtools/lib/inputs.txt. Without this line it always runs
  # side by side: yes            it shares nothing with its neighbours, so they may run at the same time
  # time limit: 20m              default 10m
  # after: 20-build 3*           it does not run if one of these failed, because it would fail for the same reason
  # needs: ruff (uv tool install ruff)   a program, and how to install it. One line for each program

An item passes with exit 0. Exit 77 means that it cannot run here. That counts as a failure, unless
devtools/lib/allowed-skips.txt has a line "NN-name: reason", or "command/NN-name: reason" for one command only.
What a passing item prints stays in its log, except lines with "note:", "warning:" or "skipped:".
"""

import concurrent.futures
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import NoReturn

LIB = Path(__file__).resolve().parent
DEVTOOLS = LIB.parent
ROOT = DEVTOOLS.parent
DEFAULT_LIMIT = "10m"
SKIPPED = 77
KEEP_RUNS = 20
SHOWN_LINES = 150
SHOWN_NOTES = 10
NOTE = re.compile(r"(?:^|\s)(?:note|warning|skipped): ")
ITEM = re.compile(r"\d\d-[\w.-]+")
BACKUP = (".bak", ".swp", ".swo", ".orig", "~")

running = set()
changed_since = ""  # the commit that --changed compares with
running_lock = threading.Lock()
ending = threading.Event()  # an interrupt came, so nothing starts any more


def fail(text, code=1) -> NoReturn:
    print(text, file=sys.stderr)
    sys.exit(code)


def header(path):
    """The comment block at the top of a file, without the comment signs. A Python docstring counts too."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if lines and lines[0].startswith("#!"):
        lines = lines[1:]
    found = []
    quoted = None
    for line in lines[:200]:
        text = line.strip()
        if quoted is None and text[:3] in ('"""', "'''"):
            quoted, text = text[:3], text[3:]
            if text.endswith(quoted):
                found.append(text[:-3])
                quoted = ""
                continue
            found.append(text)
        elif quoted:
            if text.endswith(quoted):
                found.append(text[:-3])
                quoted = ""
            else:
                found.append(line.rstrip())
        elif text.startswith(("#", "//")):
            found.append(re.sub(r"^(#|//) ?", "", line.rstrip()))
        elif text or quoted is None:
            break
    return found


class Item:
    def __init__(self, path):
        self.path = path
        self.name = path.name
        lines = header(path)
        self.about = lines[0].strip() if lines else ""
        self.inputs = self.values(lines, "inputs")
        self.inputs = [word for line in self.inputs for word in line.split()]
        self.together = self.values(lines, "side by side")[:1] == ["yes"]
        self.limit = (self.values(lines, "time limit") or [DEFAULT_LIMIT])[0]
        self.needs = self.values(lines, "needs")
        self.after = " ".join(self.values(lines, "after")).split()

    @staticmethod
    def values(lines, key):
        return [
            line[len(key) + 1 :].strip() for line in lines if line.startswith(key + ":")
        ]

    def seconds(self):
        match = re.fullmatch(r"(\d+)\s*([smh]?)", self.limit)
        if not match:
            fail(
                f"{self.name}: time limit '{self.limit}' is not a number with s, m or h"
            )
        return int(match.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[match.group(2)]


def load_items(command):
    folder = DEVTOOLS / f"{command}.d"
    if not folder.is_dir():
        fail(f"{command}: {folder} is missing; its items belong there")
    items = []
    for path in sorted(folder.iterdir()):
        if path.is_dir() or path.name.endswith(BACKUP) or path.name.startswith("."):
            continue
        if not ITEM.fullmatch(path.name):
            continue
        if not os.access(path, os.X_OK):
            fail(
                f"{command}: {path.relative_to(ROOT)} is not executable, so it would never run. Run: chmod +x {path}"
            )
        items.append(Item(path))
        items[-1].seconds()  # a wrong time limit ends the run before any item starts
    if not items:
        fail(f"{command}: no items named NN-name in {folder.relative_to(ROOT)}")
    return items


def settings():
    """devtools/lib/inputs.txt: lines 'shared:', 'unchecked:', 'untested:', 'broad groups:' and '@name:' with patterns."""
    found = {"shared": [], "unchecked": [], "untested": [], "broad groups": []}
    path = LIB / "inputs.txt"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0].strip()
            if ":" in line:
                key, words = line.split(":", 1)
                found.setdefault(key.strip(), []).extend(words.split())
    return found


def expand(words, config):
    patterns = []
    for word in words:
        if word.startswith("@"):
            if word not in config:
                fail(f"devtools/lib/inputs.txt has no group {word}")
            patterns += expand(config[word], config)
        else:
            patterns.append(word)
    return patterns


def matches(name, patterns):
    for pattern in patterns:
        if pattern.endswith("/") and (
            name.startswith(pattern) or fnmatch.fnmatchcase(name, pattern + "*")
        ):
            return True
        if name == pattern or fnmatch.fnmatchcase(name, pattern):
            return True
    return False


# ---------------------------------------------------------------- changed files


def git(*args):
    return subprocess.run(
        ["git", *args], cwd=str(ROOT), capture_output=True, text=True, check=True
    ).stdout


def default_branch():
    try:
        return (
            git("symbolic-ref", "--short", "refs/remotes/origin/HEAD")
            .strip()
            .split("/", 1)[1]
        )
    except subprocess.CalledProcessError:
        pass
    names = git("branch", "--all", "--format=%(refname:short)").split()
    for name in ("main", "master", "trunk", "develop"):
        if name in names or f"origin/{name}" in names:
            return name
    raise LookupError("no default branch was found")


class MergeBaseError(LookupError):
    """The default branch is known but cannot safely anchor changed-line coverage."""


def comparison():
    """The commit to compare with, and its description. LookupError if there is none."""
    try:
        if Path(git("rev-parse", "--show-toplevel").strip()).resolve() != ROOT:
            raise LookupError("this folder is not the root of a Git repository")
        git("rev-parse", "--verify", "HEAD")
        branch = default_branch()
        current = git("rev-parse", "--abbrev-ref", "HEAD").strip()
        if current != branch:
            # A local default branch can lag behind the checkout by many merges.
            remote = f"refs/remotes/origin/{branch}"
            tracked = (
                remote
                in git("for-each-ref", "--format=%(refname)", remote).splitlines()
            )
            target = remote if tracked else f"refs/heads/{branch}"
            name = f"origin/{branch}" if tracked else branch
            try:
                bases = git("merge-base", "--all", target, "HEAD").splitlines()
            except subprocess.CalledProcessError as error:
                raise MergeBaseError(
                    f"cannot find a merge base with {name}. Check the fetched history"
                ) from error
            if len(bases) != 1:
                raise MergeBaseError(f"no unique merge base with {name}")
            return bases[0], f"the merge base with {name}"
        try:
            return git(
                "merge-base", f"origin/{branch}", "HEAD"
            ).strip(), f"the last push of {branch}"
        except subprocess.CalledProcessError:
            if not git("status", "--porcelain").strip():
                raise LookupError(
                    f"{branch} has no remote and no uncommitted change"
                ) from None
            return git("rev-parse", "HEAD").strip(), "the last commit"
    except (OSError, subprocess.CalledProcessError):
        raise LookupError("this is not a Git repository with a commit") from None


def changed_files(base):
    """Files that differ from the base, uncommitted and new ones included. A renamed file counts under both names."""
    different = git("diff", "--name-only", "--no-renames", "-z", base)
    new = git("ls-files", "--others", "--exclude-standard", "-z")
    return sorted({name for name in (different + new).split("\0") if name})


def select(command, items, changed, config):
    """The items to run, each with its reason and the changed files it reads. One changed file nobody claims runs all.

    An item's inputs win over 'unchecked:' and 'untested:', which only say that a file nobody claims is no surprise."""
    unchecked = expand([*config["unchecked"], *config["untested"]], config)
    shared = [f"devtools/{command}", "devtools/lib/", *expand(config["shared"], config)]
    relevant = [name for name in changed if not matches(name, unchecked)]
    common = next((name for name in relevant if matches(name, shared)), None)
    if common:
        return {
            item.name: (common, relevant) for item in items
        }, f"{common} can affect every item"
    chosen = {}
    claimed = set()
    for item in items:
        own = item.path.relative_to(ROOT).as_posix()
        if not item.inputs:
            chosen[item.name] = ("it names no inputs", relevant)
            claimed.add(own)
            continue
        patterns = [*expand(item.inputs, config), own]
        hits = [name for name in changed if matches(name, patterns)]
        claimed.update(hits)
        if hits:
            chosen[item.name] = (hits[0], hits)
    orphan = next((name for name in relevant if name not in claimed), None)
    if orphan:
        reason = f"no item names {orphan} as input (add it to one, or to 'unchecked:' in devtools/lib/inputs.txt)"
        return {item.name: (orphan, relevant) for item in items}, reason
    return chosen, None


# ---------------------------------------------------------------- state, lock and timings


def state_folder(command):
    name = f"{ROOT.name}-{hashlib.sha256(str(ROOT).encode()).hexdigest()[:8]}"
    homes = [
        os.environ.get("DEVTOOLS_STATE"),
        os.path.join(
            os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
            "devtools",
        ),
        os.path.join(tempfile.gettempdir(), f"devtools-{os.getuid()}"),
    ]
    for home in filter(None, homes):
        folder = Path(home) / name / command
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=str(folder)):
                return folder
        except OSError:
            continue  # a sandbox can forbid writing in the home folder
    return fail("devtools: no folder for logs can be written; set DEVTOOLS_STATE")


def is_live(run):
    """Whether the process that writes this log folder still runs. Its id is the end of the folder's name.

    A folder untouched for a day is old, since its process id may belong to another program by now."""
    try:
        if time.time() - run.stat().st_mtime > 86400:
            return False
        os.kill(int(run.name.rsplit("-", 1)[-1]), 0)
    except (ProcessLookupError, FileNotFoundError):
        return False
    except (PermissionError, ValueError):
        pass
    return True


def start_log(state):
    runs = sorted(
        path
        for path in state.iterdir()
        if path.is_dir() and re.match(r"\d{8}-", path.name) and not is_live(path)
    )
    for old in runs[: -KEEP_RUNS + 1]:
        shutil.rmtree(old, ignore_errors=True)
    folder = state / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    folder.mkdir()
    return folder


def take_turn(command, state):
    """One full run at a time in a checkout. The lock ends with this process, however it ends."""
    if os.environ.get("DEVTOOLS_RUN") == str(ROOT):
        return None  # started by an item of the run that holds the lock
    # A file of its own: Git replaces the command's file, and a lock on the old one would hold nobody back.
    handle = open(state / "lock", "a")
    holder = state / "full-run.txt"
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        who = holder.read_text().strip() if holder.is_file() else "another process"
        print(
            f"{command}: waiting for the full run that is already going on here ({who})",
            flush=True,
        )
        fcntl.flock(handle, fcntl.LOCK_EX)
    holder.write_text(f"process {os.getpid()}, since {time.strftime('%H:%M:%S')}")
    return handle


def note_timings(state, results):
    with open(state / "timings.jsonl", "a", encoding="utf-8") as file:
        for item, result in results:
            if result["rc"] == 0:
                row = {
                    "item": item.name,
                    "seconds": round(result["seconds"], 2),
                    "cpu": round(result["cpu"], 2),
                    "at": int(time.time()),
                    "load": round(os.getloadavg()[0], 1),
                    "selected": result["selected"],
                }
                file.write(json.dumps(row) + "\n")


def show_timings(state, wanted):
    path = state / "timings.jsonl"
    rows = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if not row["selected"] and wanted in (None, row["item"], row["item"][3:]):
                rows.setdefault(row["item"], []).append(row)
    if not rows:
        print(
            "No complete passing run"
            + (f" of {wanted}" if wanted else "")
            + " has been measured yet."
        )
        return
    print(
        f"{'item':32}{'runs':>5}{'median':>10}{'latest':>10}{'processor':>11}  (seconds; runs on all inputs only)"
    )
    order = sorted(
        rows, key=lambda name: -statistics.median(row["seconds"] for row in rows[name])
    )
    for name in order:
        seconds = [row["seconds"] for row in rows[name]]
        cpu = [row["cpu"] for row in rows[name]]
        grown = (
            len(cpu) > 3
            and cpu[-1] > 1.5 * statistics.median(cpu[:-1])
            and cpu[-1] > statistics.median(cpu[:-1]) + 2
        )
        note = "  uses much more processor time than before" if grown else ""
        print(
            f"{name:32}{len(cpu):5}{statistics.median(seconds):10.1f}{seconds[-1]:10.1f}{cpu[-1]:11.1f}{note}"
        )


# ---------------------------------------------------------------- running


def side_by_side():
    wanted = os.environ.get("DEVTOOLS_JOBS", "")
    if wanted.isdigit() and int(wanted) > 0:
        return int(wanted)
    jobs = min(4, max(1, (os.cpu_count() or 2) // 2))
    try:
        free = re.search(
            r"^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M
        )
        if free:
            jobs = min(jobs, max(1, int(free.group(1)) // 1000000))
    except OSError:
        pass
    return jobs


def stop(process, how):
    try:
        os.killpg(process.pid, how)
    except (ProcessLookupError, PermissionError):
        pass


def wait_for(process, seconds):
    """Wait with a time limit. Returns the exit status, or None at the limit, and the processor time."""
    end = time.monotonic() + seconds
    pause = 0.01
    while True:
        pid, status, usage = os.wait4(process.pid, os.WNOHANG)
        if pid:
            process.returncode = (
                os.WEXITSTATUS(status)
                if os.WIFEXITED(status)
                else 128 + os.WTERMSIG(status)
            )
            return process.returncode, usage.ru_utime + usage.ru_stime
        if time.monotonic() > end:
            return None, 0.0
        time.sleep(pause)
        pause = min(pause * 1.5, 0.2)


def run_item(item, args, log, changed, blocker):
    result = {"rc": 1, "seconds": 0.0, "cpu": 0.0, "selected": changed is not None}
    path = log / f"{item.name}.log"
    result["log"] = path
    if blocker:
        result["blocker"] = blocker
        return result
    missing = [need for need in item.needs if not shutil.which(need.split()[0])]
    if missing:
        path.write_text(
            "".join(f"This needs a missing program: {need}\n" for need in missing)
        )
        return result
    env = {**os.environ, "DEVTOOLS_RUN": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("DEVTOOLS_CHANGED", None)
    if changed is not None:
        names = log / f"{item.name}.changed"
        names.write_text("".join(f"{name}\n" for name in changed))
        env["DEVTOOLS_CHANGED"] = str(names)
        env["DEVTOOLS_BASE"] = changed_since
    start = time.monotonic()
    with open(path, "wb") as output:
        try:
            # Under the lock, so that an interrupt either sees this process or keeps it from starting.
            with running_lock:
                if ending.is_set():
                    return result
                process = subprocess.Popen(
                    [str(item.path), *args],
                    cwd=str(ROOT),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                running.add(process)
        except OSError as error:
            output.write(f"{item.path} could not be started: {error}\n".encode())
            return result
        rc, cpu = wait_for(process, item.seconds())
        if rc is None:
            stop(process, signal.SIGTERM)
            if wait_for(process, 5)[0] is None:
                stop(process, signal.SIGKILL)
                wait_for(process, 5)
            output.write(
                f"\nStopped at its time limit of {item.limit}. If it is meant to take longer, "
                f"change the line '# time limit:' in {item.path.relative_to(ROOT)}.\n".encode()
            )
            rc = 124
        with running_lock:
            running.discard(process)
        stop(process, signal.SIGTERM)  # whatever the item left behind
    result.update(rc=rc, cpu=cpu, seconds=time.monotonic() - start)
    return result


def last_lines(path):
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    cut = len(lines) - SHOWN_LINES
    if cut > 0:
        lines = [
            f"... {cut} earlier lines are in {path}",
            *lines[-SHOWN_LINES:],
        ]
    return "\n".join("    " + line for line in lines)


def notes(path):
    """What a passed item said that the reader must see."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    lines = [line.strip() for line in lines if NOTE.search(line)]
    if len(lines) > SHOWN_NOTES:
        more = f"... {len(lines) - SHOWN_NOTES} more are in {path}"
        lines = [*lines[:SHOWN_NOTES], more]
    return "".join(f"\n        {line}" for line in lines)


def allowed_skips(command):
    path = LIB / "allowed-skips.txt"
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    found = {}
    for line in lines:
        if ":" in line and not line.startswith("#"):
            name, reason = line.split(":", 1)
            where, _, item = name.strip().rpartition("/")
            if where in ("", command):
                found[item] = reason.strip()
    return found


def show(item, result, skips):
    """Print an item's one line, and what it said if it failed."""
    if "blocker" in result:
        print(f"  not run  {item.name}, because {result['blocker']} failed", flush=True)
        return "not run"
    took = f"{result['seconds']:.1f} s"
    if result["rc"] == SKIPPED and item.name in skips:
        print(f"  skip  {item.name}: {skips[item.name]}", flush=True)
        return "skipped"
    if result["rc"] == 0:
        print(f"  ok    {item.name} ({took}){notes(result['log'])}", flush=True)
        return "ok"
    note = f"exit {result['rc']}"
    if result["rc"] == SKIPPED:
        note = (
            "it cannot run here, and devtools/lib/allowed-skips.txt does not allow that"
        )
    print(
        f"  FAIL  {item.name} ({note}, {took})\n{last_lines(result['log'])}", flush=True
    )
    return "failed"


def run(command, items, options, selection, log):
    """Run the items. Neighbours marked 'side by side' go together, and lines come out in order."""
    skips = allowed_skips(command)
    jobs = side_by_side()
    done = []
    halted = False
    position = 0
    while position < len(items) and not halted:
        group = [items[position]]
        while (
            options["kind"] == "checks"
            and group[0].together
            and position + len(group) < len(items)
            and items[position + len(group)].together
            # One that waits for an item of the group starts the next group.
            and not any(
                matches(earlier.name, items[position + len(group)].after)
                for earlier in group
            )
        ):
            group.append(items[position + len(group)])
        position += len(group)
        stopped = threading.Event()
        failed = [
            item.name
            for item, result in done
            if result["state"] in ("failed", "not run")
        ]

        def work(item, stopped=stopped, failed=failed):
            if stopped.is_set():
                return None
            changed = selection[item.name][1] if selection is not None else None
            blocker = next((name for name in failed if matches(name, item.after)), None)
            result = run_item(item, options["args"], log, changed, blocker)
            if result["rc"] not in (0, SKIPPED) and options["fail fast"]:
                stopped.set()
            return result

        with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
            for item, future in [(item, pool.submit(work, item)) for item in group]:
                result = future.result()
                if result is None:
                    halted = True
                    continue
                result["state"] = show(item, result, skips)
                done.append((item, result))
                if result["state"] == "failed" and options["fail fast"]:
                    halted = True
    return done


def group_lives(process):
    try:
        os.waitpid(
            process.pid, os.WNOHANG
        )  # an ended process counts until somebody asks
    except ChildProcessError:
        pass
    try:
        os.killpg(process.pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def interrupted(number, _frame):
    with running_lock:
        ending.set()
        left = list(running)
    for process in left:
        stop(process, signal.SIGTERM)
    end = time.monotonic() + 5
    while left and time.monotonic() < end:
        time.sleep(0.05)
        left = [process for process in left if group_lives(process)]
    for process in left:
        stop(process, signal.SIGKILL)
    os._exit(128 + number)


# ---------------------------------------------------------------- the command line


def usage(command, kind, items):
    lines = header(DEVTOOLS / command)
    own = Item.values(lines, "option")
    lines = [line for line in lines if not line.startswith(("kind:", "option:"))]
    print("\n".join(lines).rstrip())
    print("\nOptions:")
    if kind == "checks":
        print("  (none)         run every item, then list all failures")
        if command == "validate" or any(item.inputs for item in items):
            print(
                "  --changed      only what your changes can affect, uncommitted and new files included"
            )
        print("  --fail-fast    stop at the first failure")
    else:
        print("  (none)         run every step in order, up to the first failure")
        print("  --from ITEM    start at this step, for example after a failure")
    print(
        "  --only ITEM    run one item, as NN-name or name. Can be repeated or take a comma-separated list"
    )
    print("  --timings [ITEM]   how long the items take, and what became slower")
    for line in own:
        print(f"  {line}")
    print("  -- ARGS        pass the rest to every item")
    print(
        "\nExit: 0 it worked, 1 something failed, 2 wrong use. Each run keeps its full output and names the folder."
    )
    print(f"\nItems (devtools/{command}.d/):")
    for item in items:
        print(f"  {item.name:28} {item.about}")


def parse(command, kind, items, words):
    options = {
        "kind": kind,
        "changed": False,
        "fail fast": kind == "steps",
        "only": [],
        "from": None,
        "args": [],
    }

    def misuse(text):
        print(f"devtools/{command}: {text}\n", file=sys.stderr)
        sys.stdout = sys.stderr
        usage(command, kind, items)
        sys.exit(2)

    def find(name):
        found = [item for item in items if name in (item.name, item.name[3:])]
        return found[0] if len(found) == 1 else misuse(f"no single item named '{name}'")

    def value(word):
        if not words or words[0].startswith("-") or not words[0]:
            misuse(f"{word} needs the name of an item")
        return words.pop(0)

    while words:
        word = words.pop(0)
        if word in ("-h", "--help"):
            usage(command, kind, items)
            sys.exit(0)
        elif word == "--":
            options["args"], words = words, []
        elif word == "--only":
            options["only"] += [find(name) for name in value(word).split(",")]
        elif word == "--from" and kind == "steps":
            options["from"] = find(value(word))
        elif word == "--changed" and kind == "checks":
            options["changed"] = True
        elif word == "--fail-fast" and kind == "checks":
            options["fail fast"] = True
        elif word == "--timings":
            wanted = find(words.pop(0)).name if words else None
            if words:
                misuse("--timings takes at most one item")
            show_timings(state_folder(command), wanted)
            sys.exit(0)
        else:
            misuse(f"unknown argument '{word}'")
    if options["only"] and (options["changed"] or options["from"]):
        misuse("--only cannot be combined with --changed or --from")
    return options


def in_full(command):
    if command != "validate":
        return ""
    return " Run devtools/validate in full before a merge or handoff."


def warn_untested(names):
    if names:
        print(
            f"No check covers {', '.join(names)} ('untested:' in devtools/lib/inputs.txt). Test that yourself and say so."
        )


def main(command, words):
    entry = DEVTOOLS / command
    lines = header(entry)
    kind = (Item.values(lines, "kind") or ["checks"])[0]
    if kind not in ("checks", "steps"):
        fail(f"devtools/{command}: kind must be checks or steps, not {kind}")
    items = load_items(command)
    options = parse(command, kind, items, list(words))
    chosen, selection, untested = items, None, []
    if options["only"]:
        chosen = [item for item in items if item in options["only"]]
    elif options["from"]:
        chosen = items[items.index(options["from"]) :]
    elif options["changed"]:
        try:
            base, against = comparison()
            globals()["changed_since"] = base
            changed = changed_files(base)
            config = settings()
            selection, everything = select(command, items, changed, config)
            patterns = expand(config["untested"], config)
            untested = [name for name in changed if matches(name, patterns)]
            print(f"{command}: {len(changed)} files differ from {against}")
            if everything:
                print(f"  everything runs: {everything}")
                selection = None
            else:
                for item in items:
                    if item.name in selection:
                        print(f"  run   {item.name}: {selection[item.name][0]}")
                left = [item.name for item in items if item.name not in selection]
                if left:
                    print(f"  not affected: {', '.join(left)}")
                chosen = [item for item in items if item.name in selection]
        except LookupError as error:
            print(f"{command}: everything runs, because {error}")
        if not chosen:
            print(
                f"{command}: nothing was checked, because no item reads the changed files.{in_full(command)}"
            )
            warn_untested(untested)
            return 0
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupted)
    state = state_folder(command)
    full = len(chosen) == len(items)
    turn = take_turn(command, state) if full and kind == "checks" else None
    log = start_log(state)
    start = time.monotonic()
    results = run(command, chosen, options, selection, log)
    note_timings(state, results)
    if turn:
        turn.close()
    by_state = {
        name: [item.name for item, result in results if result["state"] == name]
        for name in ("ok", "failed", "skipped", "not run")
    }
    took = f"{time.monotonic() - start:.0f} s"
    skipped = f", {len(by_state['skipped'])} skipped" if by_state["skipped"] else ""
    if by_state["failed"]:
        unrun = len(chosen) - len(results)
        rest = f", {unrun} not started" if unrun else ""
        if by_state["not run"]:
            rest += f", {len(by_state['not run'])} not run after them"
        print(
            f"{command}: FAILED, {len(by_state['failed'])} of {len(chosen)}{skipped}{rest} in {took}. Full output: {log}"
        )
        for name in by_state["failed"]:
            print(
                f"  devtools/{command} --only {name}"
                if kind == "checks"
                else f"  after the fix: devtools/{command} --from {name}"
            )
        return 1
    verdict = f"{command}: ok, {len(by_state['ok'])} of {len(items)} passed{skipped} in {took}. Full output: {log}"
    if not full and kind == "checks":
        verdict += f"\nOnly a part ran.{in_full(command)}"
    print(verdict)
    warn_untested(untested)
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2 or not (DEVTOOLS / Path(sys.argv[1]).name).is_file():
        fail("usage: run_parts.py COMMAND [OPTIONS]; call devtools/COMMAND instead", 2)
    try:
        code = main(Path(sys.argv[1]).name, sys.argv[2:])
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        fail(
            f"devtools/{Path(sys.argv[1]).name}: stopped, because a pipe cut off its output. Run it without one."
        )
    sys.exit(code)
