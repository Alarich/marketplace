"""Set up the coding agents on this machine: rules, plugin, external skills and OpenSpec.

External skills are not part of this repository. external/skills.json names a
commit and the SHA-256 of every file. Nothing is written unless all of them match.
"""

import argparse
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

SCRIPTS = str(Path(__file__).resolve().parent)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
from antigravity_homes import antigravity_homes  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "external" / "skills.json"
OPENSPEC = ROOT / "external" / "openspec"
OPENSPEC_PACKAGE = "node_modules/@fission-ai/openspec"
PLUGIN = "agent-defaults@ai-dev-tools"
CACHE = "/plugins/cache/"  # where clients keep a folder for each plugin version
MARKETPLACE = "https://github.com/alarich/marketplace"
AGENTS_SKILLS_ENTRY = "~/.agents/skills"
ARCHIVED_PLUGINS = {"gitlab-report"}
WINDOWS = os.name == "nt"


class SetupError(Exception):
    """A step that can't go on. The other steps still run."""


def home(variable, default):
    return Path(os.environ.get(variable) or Path.home() / default).expanduser()


def data_dir():
    base = os.environ.get("AI_DEV_TOOLS_DATA_HOME")
    if not base:
        base = home("XDG_DATA_HOME", ".local/share") / "ai-dev-tools"
    return Path(base) / "agent-defaults"


def skill_homes():
    # Codex, Copilot CLI, Pi and OpenCode all read ~/.agents/skills. Claude Code reads only its own folder.
    homes = [Path.home() / ".agents" / "skills"]
    claude = home("CLAUDE_CONFIG_DIR", ".claude")
    return [*homes, claude / "skills"] if claude.is_dir() else homes


def agent_homes():
    """Each client's agent folder with its file suffix and format. Pi has no agents."""
    config = home("XDG_CONFIG_HOME", ".config")
    places = (
        (home("CLAUDE_CONFIG_DIR", ".claude"), ".md", bytes),
        (home("COPILOT_HOME", ".copilot"), ".agent.md", bytes),
        (home("CODEX_HOME", ".codex"), ".toml", codex_agent),
        (home("OPENCODE_CONFIG_DIR", config / "opencode"), ".md", bytes),
    )
    homes = [(base / "agents", *rest) for base, *rest in places if base.is_dir()]
    homes.extend(
        (base / "config" / "agents", ".md", bytes) for base in antigravity_homes()
    )
    return homes


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            return response.read()
    except http.client.HTTPException as error:
        raise SetupError(f"{url}: {error!r}") from error


def fetch(repo, commit, path):
    return get(f"https://raw.githubusercontent.com/{repo}/{commit}/{path}")


def codex_agent(content):
    """Turn a Markdown agent into the TOML that Codex reads."""
    _, front, body = content.decode().split("---\n", 2)
    fields = dict(line.split(": ", 1) for line in front.splitlines())
    # A JSON string is also a TOML string.
    return "".join(
        f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
        for key, value in (
            ("name", fields["name"]),
            ("description", fields["description"].strip("\"'")),
            ("developer_instructions", body.strip() + "\n"),
        )
    ).encode()


def download(lock):
    """Return the files of each skill and agent, after checking every hash."""
    wanted = [
        (source, path, entry)
        for source in lock["sources"]
        for path, entry in source["files"].items()
    ]
    with ThreadPoolExecutor(8) as pool:
        contents = list(
            pool.map(lambda w: fetch(w[0]["repo"], w[0]["commit"], w[1]), wanted)
        )
    wrong = [
        f"{source['repo']}/{path}"
        for (source, path, entry), content in zip(wanted, contents)
        if sha256(content) != entry["sha256"]
    ]
    if wrong:
        raise SetupError(f"downloaded files differ from the lock: {', '.join(wrong)}")
    by_path = {
        (source["repo"], path): (content, entry.get("executable", False))
        for (source, path, entry), content in zip(wanted, contents)
    }
    skills, agents = {}, {}
    for source in lock["sources"]:
        for folder in source["skills"]:
            skills[PurePosixPath(folder).name] = {
                path.removeprefix(folder + "/"): by_path[source["repo"], path]
                for path in source["files"]
                if path.startswith(folder + "/")
            }
        for path in source.get("agents", []):
            agents[PurePosixPath(path).stem] = by_path[source["repo"], path][0]
    return skills, agents


def own_skills():
    """This plugin's skills, for Windows, where its hooks and so the plugin don't run."""
    return {
        folder.name: {
            file.relative_to(folder).as_posix(): (file.read_bytes(), False)
            for file in folder.rglob("*")
            if file.is_file() and "__pycache__" not in file.parts
        }
        for folder in (ROOT / "skills").iterdir()
    }


def tree(path):
    """The files of an installed skill or agent as {name: hash}, or None if it is a link or missing."""
    if path.is_symlink() or not path.exists():
        return None
    if path.is_file():
        return {"": sha256(path.read_bytes())}
    return {
        file.relative_to(path).as_posix(): sha256(file.read_bytes())
        for file in path.rglob("*")
        if file.is_file() and "__pycache__" not in file.parts
    }


def targets(skills, agents):
    """Every path to install with its files."""
    result = {}
    for folder in skill_homes():
        for name, files in skills.items():
            result[folder / name] = files
    for folder, suffix, convert in agent_homes():
        for name, content in agents.items():
            result[folder / (name + suffix)] = {"": (convert(content), False)}
    return result


def put(path, files, aside=False, mode=None):
    """Write a file or folder beside its target, then move it into place. Keep the old one if aside."""
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(dir=path.parent, prefix=".agent-setup-"))
    try:
        new = staged / "new"
        for name, (content, executable) in files.items():
            file = new / name if name else new
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)
            file.chmod(
                mode
                if mode is not None and not name
                else 0o755
                if executable
                else 0o644
            )
        if aside:
            print(f"{path}: the old copy is in {set_aside(path)}")
        elif path.is_dir():
            path.rename(staged / "old")
        new.replace(path)
    finally:
        if not path.exists() and (staged / "old").exists():
            (staged / "old").rename(path)
        shutil.rmtree(staged, ignore_errors=True)


def matches(path, expected):
    """Compare an installed skill or agent with {name: (hash, executable)}."""
    if tree(path) != {name: digest for name, (digest, _) in expected.items()}:
        return False
    return WINDOWS or all(
        bool((path / name).stat().st_mode & 0o100) == executable
        for name, (_, executable) in expected.items()
    )


class Record:
    """What this command installed, so that it never overwrites anyone else's files.

    Each path has the hashes that may be there: of the installed files and, during
    an update, also of the new ones. An interrupted update stays its own that way.
    """

    def __init__(self):
        self.path = data_dir() / "installed.json"
        self.items = json.loads(self.path.read_text()) if self.path.exists() else {}

    def save(self, items):
        if items != self.items:
            self.items = items
            self.path.parent.mkdir(parents=True, exist_ok=True)
            put(self.path, {"": (json.dumps(items, indent=1).encode(), False)})

    def state(self, path, files):
        if not path.exists() and not path.is_symlink():
            return "absent"
        if matches(path, {n: (sha256(c), x) for n, (c, x) in files.items()}):
            return "current"
        return "outdated" if self.owns(path) else "foreign"

    def owns(self, path):
        return tree(path) in self.items.get(str(path), [])


def set_aside(path):
    folder = data_dir() / "replaced" / time.strftime("%Y%m%d-%H%M%S")
    kept = folder / str(path.relative_to(path.anchor)).replace(os.sep, "__")
    folder.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        kept.with_name(kept.name + ".link").write_text(os.readlink(path))
        path.unlink()
    else:
        shutil.move(path, kept)
    return folder


def install_files(wanted, record, replace):
    """Install what is missing or old. Return the paths left alone."""
    states = {path: record.state(path, files) for path, files in wanted.items()}
    left = [p for p, state in states.items() if state == "foreign" and not replace]
    change = [p for p, s in states.items() if s != "current" and p not in left]
    # Another tool may have installed the same files. Without --replace they stay that tool's.
    own = {str(p) for p in wanted if p in change or replace or record.owns(p)}
    new = {
        str(path): [{name: sha256(content) for name, (content, _) in files.items()}]
        for path, files in wanted.items()
        if str(path) in own
    }
    record.save(record.items | {n: record.items.get(n, []) + new[n] for n in new})
    for path in change:
        put(path, wanted[path], aside=states[path] == "foreign")
    # Remove what an earlier version installed and this one doesn't, if it is unchanged.
    # Leave the folders of other profiles alone.
    folders = {*skill_homes(), *(folder for folder, *_ in agent_homes())}
    dropped = [
        path
        for path in map(Path, record.items)
        if path not in wanted and path.parent in folders
    ]
    for path in dropped:
        if record.owns(path):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
            print(f"{path}: removed, it is no longer in the list")
    gone = {str(path) for path in dropped}
    record.save({n: t for n, t in (record.items | new).items() if n not in gone})
    current = len(wanted) - len(change) - len(left)
    print(f"skills: {len(change)} installed or updated, {current} current")
    return left


def run(*command, **options):
    # On Windows npm and the clients are .cmd files, which only a full path starts.
    program = shutil.which(command[0])
    if not program:
        raise SetupError(f"{command[0]} is not on PATH")
    result = subprocess.run(
        [program, *command[1:]],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
        **options,
    )
    if result.returncode:
        text = (result.stderr or result.stdout).strip()
        raise SetupError(f"{' '.join(map(str, command))}: {text}")
    return result.stdout


def install_rules():
    script = ROOT / "bin" / "agent-defaults"
    env = {**os.environ, "PYTHONUTF8": "1"}
    print(run(sys.executable, script, "install", env=env).strip())


def has_plugin(listing):
    """Codex also lists the plugins of a marketplace that are not installed."""
    return any(
        PLUGIN in line.split() and "not installed" not in line
        for line in listing.splitlines()
    )


def install_in_pi():
    """Pi loads the plugin from a folder, so that must be one which no client update replaces."""
    # Pi lists a package relative to its own folder, and also by its full path while that exists.
    base = home("PI_CODING_AGENT_DIR", ".pi/agent")
    found = {
        os.path.normpath(base / line.strip())
        for line in run("pi", "list").splitlines()
        if "agent-defaults" in line
    }
    replaced = {path for path in found if CACHE in path}
    missing = found == replaced
    if missing:
        if CACHE in ROOT.as_posix():
            raise SetupError(
                f"pi: run this from a clone, because updates replace the folder {ROOT}"
            )
        run("pi", "install", str(ROOT))
    for path in sorted(replaced):
        run("pi", "remove", path)
    return missing or bool(replaced)


def install_plugin():
    """Add this plugin to the clients that lack it. Updates stay with each client."""
    problems = []
    for client, add in (
        ("claude", "install"),
        ("copilot", "install"),
        ("codex", "add"),
        ("pi", "install"),
    ):
        if not shutil.which(client):
            continue
        try:
            if client == "pi":
                if not install_in_pi():
                    continue
            else:
                if has_plugin(run(client, "plugin", "list")):
                    continue
                if "ai-dev-tools" not in run(client, "plugin", "marketplace", "list"):
                    run(client, "plugin", "marketplace", "add", MARKETPLACE)
                run(client, "plugin", add, PLUGIN)
            print(f"{client}: plugin installed")
        except (SetupError, OSError) as error:
            problems.append(str(error))
    if problems:
        raise SetupError("\n".join(problems))


def openspec_version():
    package = json.loads((OPENSPEC / "package.json").read_text())
    return package["dependencies"]["@fission-ai/openspec"]


def openspec_folder():
    """Its name changes with the lock, so that a new dependency also means a new install."""
    lock = sha256((OPENSPEC / "package-lock.json").read_bytes())
    return data_dir() / f"openspec-{openspec_version()}-{lock[:12]}"


def launchers():
    """The commands to put on PATH, as {path: content}. None means a link to the program."""
    program = openspec_folder() / OPENSPEC_PACKAGE / "bin" / "openspec.js"
    folder = Path.home() / ".local" / "bin"
    if not WINDOWS:
        return program, {folder / "openspec": None}
    return program, {
        folder / "openspec.cmd": f'@node "{program}" %*\r\n',
        folder / "openspec": f'#!/bin/sh\nexec node "{program.as_posix()}" "$@"\n',
    }


def launcher_is_ours(path):
    """Whether it is absent or starts an OpenSpec that npm or this command installed."""
    if path.is_symlink():
        return OPENSPEC_PACKAGE in Path(os.readlink(path)).as_posix()
    if not path.exists():
        return True
    return OPENSPEC_PACKAGE in path.read_text(errors="replace").replace("\\", "/")


def launcher_state(path, program, content):
    if content is None:
        return path.is_symlink() and Path(os.readlink(path)) == program
    return path.is_file() and path.read_bytes() == content.encode()


def other_openspec(commands):
    """Say so if `openspec` starts something else than the installed command."""
    first = shutil.which("openspec")
    if first and Path(first) in commands:
        return None
    folder = next(iter(commands)).parent
    return f"`openspec` starts {first or 'nothing'}. Put {folder} first on PATH"


def install_openspec(replace):
    version = openspec_version()
    program, commands = launchers()
    folder = openspec_folder()
    if not program.exists():
        folder.parent.mkdir(parents=True, exist_ok=True)
        staged = Path(tempfile.mkdtemp(dir=folder.parent, prefix=".openspec-"))
        try:
            for name in ("package.json", "package-lock.json"):
                shutil.copy(OPENSPEC / name, staged)
            # npm ci checks each package against the hash in package-lock.json.
            run("npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund", cwd=staged)
            found = run("node", staged / program.relative_to(folder), "--version")
            if found.strip() != version:
                raise SetupError(f"OpenSpec says it is {found.strip()}, not {version}")
            shutil.rmtree(folder, ignore_errors=True)
            staged.rename(folder)
        finally:
            shutil.rmtree(staged, ignore_errors=True)
    for path, content in commands.items():
        if launcher_state(path, program, content):
            continue
        if not launcher_is_ours(path):
            if not replace:
                raise SetupError(f"left alone, {path} is another program")
            set_aside(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        if content is None:
            path.symlink_to(program)
        else:
            path.write_bytes(content.encode())
    for old in data_dir().glob("openspec-*"):
        if old != folder:
            shutil.rmtree(old, ignore_errors=True)
    if problem := other_openspec(commands):
        raise SetupError(f"OpenSpec {version} is installed, but {problem}")
    print(f"openspec: {version}")


def marketplace_root():
    if (
        CACHE not in ROOT.as_posix()
        and (ROOT.parent / ".claude-plugin" / "marketplace.json").is_file()
    ):
        return ROOT.parent
    claude_mkt = (
        home("CLAUDE_CONFIG_DIR", ".claude")
        / "plugins"
        / "marketplaces"
        / "ai-dev-tools"
    )
    if (claude_mkt / ".claude-plugin" / "marketplace.json").is_file():
        return claude_mkt
    return None


def marketplace_skill_dirs():
    """Return active marketplace plugin skills/ folders, or None when running from a cache without a clone."""
    mkt = marketplace_root()
    if mkt is not None:
        resolved_mkt = mkt.resolve()
        manifest = json.loads(
            (mkt / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
        )
        dirs = []
        for entry in manifest.get("plugins", []):
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            source = entry.get("source")
            if (
                not name
                or name in ARCHIVED_PLUGINS
                or not isinstance(source, str)
                or not source
            ):
                continue
            skills_dir = (mkt / source).resolve() / "skills"
            if (
                resolved_mkt in skills_dir.parents
                and skills_dir.is_dir()
                and any(p.is_file() for p in skills_dir.glob("*/SKILL.md"))
            ):
                dirs.append(skills_dir)
        return sorted(dirs, key=lambda p: p.as_posix())
    if CACHE not in ROOT.as_posix() and (ROOT / "skills").is_dir():
        return [ROOT.resolve() / "skills"]
    return None


def _normalize_skill_entry_path(raw, config_dir):
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = config_dir / path
    return str(path.resolve())


def _managed_antigravity_path():
    return data_dir() / "antigravity.json"


def _load_managed_antigravity():
    path = _managed_antigravity_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _save_managed_antigravity(items, before):
    if items != before:
        put(
            _managed_antigravity_path(),
            {"": (json.dumps(items, indent=1).encode(), False)},
        )


def _antigravity_wanted_paths(plugin_dirs):
    extra = [str(d) for d in plugin_dirs] if plugin_dirs is not None else []
    return [AGENTS_SKILLS_ENTRY, *extra]


def sync_antigravity_skills(replace):
    """Wire ~/.agents/skills and marketplace plugin skills into Antigravity's skills.json."""
    homes = antigravity_homes()
    if not homes:
        return
    plugin_dirs = marketplace_skill_dirs()
    wanted_paths = _antigravity_wanted_paths(plugin_dirs)
    before = _load_managed_antigravity()
    managed = dict(before)
    problems = []
    updated_count = 0
    current_count = 0
    for base in homes:
        skills_json = base / "config" / "skills.json"
        config_dir = skills_json.parent
        existing_mode = None
        if skills_json.is_symlink():
            if not replace:
                problems.append(f"left alone, {skills_json} is a symlink")
                continue
            print(f"{skills_json}: the old copy is in {set_aside(skills_json)}")
            data = {}
        elif skills_json.exists():
            try:
                existing_mode = skills_json.stat().st_mode & 0o777
                data = json.loads(skills_json.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or not isinstance(
                    data.get("entries", []), list
                ):
                    raise ValueError("invalid skills.json schema")
            except (OSError, ValueError):
                if not replace:
                    problems.append(
                        f"left alone, {skills_json} is not a valid skills.json"
                    )
                    continue
                print(f"{skills_json}: the old copy is in {set_aside(skills_json)}")
                existing_mode = None
                data = {}
        else:
            data = {}
        existing = list(data.get("entries", []))
        wanted_norm = {_normalize_skill_entry_path(p, config_dir) for p in wanted_paths}
        prev_managed = set(managed.get(str(skills_json), []))
        dropped = prev_managed - wanted_norm if plugin_dirs is not None else set()
        kept = []
        for entry in existing:
            if (
                plugin_dirs is not None
                and isinstance(entry, dict)
                and set(entry) == {"path"}
                and isinstance(entry["path"], str)
                and _normalize_skill_entry_path(entry["path"], config_dir) in dropped
            ):
                continue
            kept.append(entry)
        present_norm = {
            _normalize_skill_entry_path(e["path"], config_dir)
            for e in kept
            if isinstance(e, dict) and isinstance(e.get("path"), str)
        }
        added_norm = set()
        for p in wanted_paths:
            norm = _normalize_skill_entry_path(p, config_dir)
            if norm not in present_norm:
                kept.append({"path": p})
                present_norm.add(norm)
                added_norm.add(norm)
        new_data = {**data, "entries": kept}
        if not skills_json.exists() or new_data != data:
            put(
                skills_json,
                {"": ((json.dumps(new_data, indent=2) + "\n").encode(), False)},
                mode=existing_mode,
            )
            updated_count += 1
        else:
            current_count += 1
        managed[str(skills_json)] = (
            sorted((prev_managed & wanted_norm) | added_norm)
            if plugin_dirs is not None
            else sorted(prev_managed | added_norm)
        )
        _save_managed_antigravity(managed, before)
        before = dict(managed)
    print(f"antigravity: {updated_count} updated, {current_count} current")
    if plugin_dirs is None:
        problems.append(
            f"antigravity: run this from a clone to wire marketplace skills, because updates replace the folder {ROOT}"
        )
    if problems:
        raise SetupError("\n".join(problems))


def antigravity_skills_ok(skills_json, wanted_paths):
    if skills_json.is_symlink() or not skills_json.is_file():
        return False
    try:
        data = json.loads(skills_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return False
    config_dir = skills_json.parent
    present = {
        _normalize_skill_entry_path(entry["path"], config_dir)
        for entry in data["entries"]
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    }
    return all(
        _normalize_skill_entry_path(p, config_dir) in present for p in wanted_paths
    )


def install(replace, external_only=False):
    problems = []

    def skills():
        found, agents = download(json.loads(LOCK.read_text()))
        if WINDOWS:
            found |= own_skills()
        left = install_files(targets(found, agents), Record(), replace)
        if left:
            raise SetupError(
                "left alone, not installed by this command or edited since: "
                + ", ".join(map(str, left))
                + ". Use --replace to move them aside"
            )

    steps = [
        lambda: install_openspec(replace),
        lambda: sync_antigravity_skills(replace),
    ]
    if not external_only or skill_problems():
        steps.insert(0, skills)
    if not external_only:
        steps.insert(0, install_rules)
        if not WINDOWS:
            steps.insert(1, install_plugin)
    for step in steps:
        try:
            step()
        except (SetupError, OSError) as error:
            problems.append(str(error))
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def skill_problems():
    expected = {}
    for source in json.loads(LOCK.read_text())["sources"]:
        for folder in source["skills"]:
            files = {
                path.removeprefix(folder + "/"): (
                    entry["sha256"],
                    entry.get("executable", False),
                )
                for path, entry in source["files"].items()
                if path.startswith(folder + "/")
            }
            for base in skill_homes():
                expected[base / PurePosixPath(folder).name] = files
        for agent in source.get("agents", []):
            entry = source["files"][agent]
            for folder, suffix, convert in agent_homes():
                digest = entry["sha256" if convert is bytes else "codex_sha256"]
                path = folder / (PurePosixPath(agent).stem + suffix)
                expected[path] = {"": (digest, False)}
    return [
        f"differs or missing: {p}"
        for p, files in expected.items()
        if not matches(p, files)
    ]


def status():
    """Compare what is installed with the lock, without the network."""
    program, commands = launchers()
    problems = skill_problems()
    if not program.exists():
        problems.append(f"differs or missing: {program}")
    for path, content in commands.items():
        if not launcher_state(path, program, content):
            problems.append(f"differs or missing: {path}")
    if not problems and (found := other_openspec(commands)):
        problems.append(found)
    ag_homes = antigravity_homes()
    if ag_homes:
        plugin_dirs = marketplace_skill_dirs()
        wanted_ag = _antigravity_wanted_paths(plugin_dirs)
        for base in ag_homes:
            skills_json = base / "config" / "skills.json"
            if not antigravity_skills_ok(skills_json, wanted_ag):
                problems.append(f"differs or missing: {skills_json}")
        if plugin_dirs is None:
            problems.append(
                f"antigravity: run this from a clone to check marketplace skills, because updates replace the folder {ROOT}"
            )
    print("\n".join(problems) or "skills, agents and OpenSpec are current")
    return 1 if problems else 0


def relock():
    """Rewrite the hashes for the commits and paths that the lock names."""
    lock = json.loads(LOCK.read_text())
    for source in lock["sources"]:
        url = f"https://api.github.com/repos/{source['repo']}/git/trees/{source['commit']}?recursive=1"
        listing = json.loads(get(url))
        if listing["truncated"]:
            raise SetupError(f"{source['repo']}: GitHub cut the file list")
        roots = [f + "/" for f in source["skills"]]
        files = {
            item["path"]: item["mode"]
            for item in listing["tree"]
            if item["type"] == "blob"
            and (
                item["path"].startswith(tuple(roots))
                or item["path"] in source.get("agents", [])
            )
        }
        for root in roots:
            if root + "SKILL.md" not in files:
                raise SetupError(f"{source['repo']}: no skill at {root}")
        for path in source.get("agents", []):
            if path not in files:
                raise SetupError(f"{source['repo']}: no agent at {path}")
        source["files"] = {}
        paths = sorted(files)
        with ThreadPoolExecutor(8) as pool:
            contents = pool.map(
                lambda path, s=source: fetch(s["repo"], s["commit"], path), paths
            )
        for path, content in zip(paths, contents):
            entry = {"sha256": sha256(content)}
            if files[path] == "100755":
                entry["executable"] = True
            if path in source.get("agents", []):
                entry["codex_sha256"] = sha256(codex_agent(content))
            source["files"][path] = entry
    LOCK.write_text(json.dumps(lock, indent=2) + "\n")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    installer = commands.add_parser("install", help="install or update everything")
    installer.add_argument(
        "--replace",
        action="store_true",
        help="move skills and commands that are in the way to a backup folder",
    )
    commands.add_parser("status", help="compare the skills and OpenSpec with the lock")
    commands.add_parser("lock", help="for maintainers: refresh the hashes in the lock")
    for name in ("sync", "doctor"):
        command = commands.add_parser(name, help="sync or verify installed clients")
        command.add_argument(
            "--eval", action="store_true", help="run paid live model probes"
        )
    args = parser.parse_args()
    try:
        if args.command in ("sync", "doctor"):
            from harness_sync import sync

            apply = args.command == "sync"
            failed = sync(apply, args.eval)
            missing = status()
            if apply and missing:
                missing = install(False, external_only=True) or status()
            return failed or missing
        if args.command == "install":
            return install(args.replace)
        return status() if args.command == "status" else relock()
    except (SetupError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
