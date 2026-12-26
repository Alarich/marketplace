"""collect_settings.py: the copies of settings on Drive are readable, so no key may be in them.

A stand-in for gitleaks reports each file that holds the word FINDING. The real program runs in
drive_backup_suite.py.
"""

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[2] / "drive-backup"
SPEC = importlib.util.spec_from_file_location(
    "drive_backup_collect_settings", PLUGIN / "collect_settings.py"
)
assert SPEC and SPEC.loader
collect = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collect)

GITLEAKS = f"""#!{sys.executable}
import json, os, sys
if os.environ.get("GITLEAKS_FAILS"):
    sys.exit(1)
source = sys.argv[sys.argv.index("--source") + 1]
found = []
for folder, _, names in os.walk(source):
    for name in names:
        path = os.path.join(folder, name)
        with open(path, "rb") as file:
            # One finding for each time, as gitleaks does.
            found += [{{"File": path}}] * file.read().count(b"FINDING")
with open(sys.argv[sys.argv.index("--report-path") + 1], "w") as file:
    json.dump(found, file)
"""


class Machine:
    """A home folder, a data folder and the commands that the program calls."""

    def __init__(self, root, monkeypatch):
        self.home = root / "home"
        self.data = root / "data/drive-backup"
        self.copies = self.data / "recovery-settings"
        self.values = root / "values"
        self.commands = root / "commands"
        for folder in (self.home, self.values, self.commands):
            folder.mkdir()
        self.command("gitleaks", GITLEAKS)
        self.monkeypatch = monkeypatch
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("PATH", f"{self.commands}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setattr(sys, "argv", ["collect_settings.py", str(self.values)])

    def command(self, name, text):
        path = self.commands / name
        path.write_text(text)
        path.chmod(0o755)

    def write(self, name, content):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return path

    def run(self, *wanted, crontab=False):
        (self.values / "settings").write_text("".join(f"{item}\n" for item in wanted))
        (self.values / "crontab").write_text("1" if crontab else "")
        (self.values / "data").write_text(str(self.data))
        return collect.main()

    def copied(self):
        """Each copied file and what it holds."""
        return {
            str(path.relative_to(self.copies)): path.read_text()
            for path in self.copies.rglob("*")
            if path.is_file()
        }


@pytest.fixture
def machine(tmp_path, monkeypatch):
    return Machine(tmp_path, monkeypatch)


@pytest.mark.parametrize(
    "line",
    [
        "password = LEAK",
        "export GITHUB_TOKEN=LEAK",
        'api-key: "LEAK"',
        "aws_secret_access_key = LEAK",
        "//registry.example/:_authToken=LEAK",
        "_auth = LEAK",
        "ACCESS_KEY='LEAK'",
        "password = 2024 LEAK",
        "password = 2024LEAK",
        "password = true-LEAK",
        "# password = LEAK",
        "extraheader = Authorization: Basic LEAKLEAK",
        "curl -H 'X-Any: Bearer LEAKLEAK'",
        "url = https://ann:LEAK@git.example/x.git",
        "run --password LEAK",
        "run --api-key=LEAK",
        "run -token LEAK",
        "0 * * * * SYNC_PASSWORD=LEAK sync",
        # .netrc, curl, fish and csh
        "machine git.example login ann password LEAK",
        "  password LEAK",
        "default login ann password LEAK",
        'user = "ann:LEAK"',
        'proxy-user "ann:LEAK"',
        "0 * * * * curl -u username:password https://git.example",
        "curl --user username:password https://git.example",
        "curl -sSu username:password https://git.example",
        "set -gx API_TOKEN LEAK",
        "setenv API_TOKEN 'LEAK'",
        # Short names
        "pass = LEAK",
        "pwd=LEAK",
        "DB_PASS=LEAK",
        "smtpPass: LEAK",
        "run --pass LEAK",
        # XML
        "<password>LEAK</password>",
        '<apiKey id="1">LEAK</apiKey>',
        "  -u ann:LEAK \\",
        '<add key="DbPassword" value="LEAK" />',
        # A name and its value
        "- {name: DB_PASSWORD, value: LEAK}",
        # In single quotes a shell replaces nothing.
        "export DB_PASSWORD='$abcLEAK'",
    ],
)
def test_a_line_with_a_key_is_dropped(line):
    assert collect.clean_lines(["a = 1\n", line + "\n", "b = 2\n"]) == [
        "a = 1\n",
        "b = 2\n",
    ]


@pytest.mark.parametrize(
    "line",
    [
        "max_tokens = 4096",
        '"max_tokens": 4096,',
        "token_ratio = 0.5",
        "use_token = false  # off",
        "password = none",
        "password =",
        "token = $(pass show example)",
        "url = https://git.example/x.git",
        "url = https://ann@git.example/x.git",
        "run --fast --user ann",
        "[tool.black]",
        "keys = left",
        "bypass = left",
        "compass: north",
        "OLDPWD=/tmp",
        "PWD=$HOME",
        "password: '$DB_PASSWORD'",
        "password: '${DB_PASSWORD}'",
        "set -gx API_TOKEN (pass show example)",
        "set -gx EDITOR vim",
        "PasswordAuthentication no",
        "user: 1000:1000",
        "docker run -u 1000:1000 example",
        "user = ann",
        "<password></password>",
        "<name>ann</name>",
        "- {name: EDITOR, value: vim}",
        # A placeholder is no XML, and other programs than curl have a -u.
        "# write it to <your-token>",
        "<your-token>",
        "# login <token> <host>",
        "5 * * * * date -u +%Y-%m-%dT%H:%M:%SZ",
        "docker run -u app:app example",
        "rsync -u host:folder .",
    ],
)
def test_a_line_without_a_key_stays(line):
    assert collect.clean_lines([line + "\n", "b = 2\n"]) == [line + "\n", "b = 2\n"]


@pytest.mark.parametrize(
    "block, rest",
    [
        # Lists and tables end at their own bracket, not at the first one or at one in a text.
        ('tokens = [\n  [\n    "LEAK",\n  ],\n  "LEAK",\n]\n', ""),
        ('tokens = [\n  "]LEAK",\n  "LEAK",\n]\n', ""),
        ("password = {\n  main = ']LEAK'\n  other = 'LEAK' }\n", ""),
        ("secret = '''\nLEAK\nLEAK\n'''\n", ""),
        ('secret = """LEAK"""\n', ""),
        # YAML blocks end where the indent ends.
        ("secret: >\n  LEAK\n\n  LEAK\n", "\n"),
        ("a:\n  password: |\n    LEAK\n  user: ann\n", "a:\n  user: ann\n"),
        ("- passwords:\n    - LEAK\n  host: a\n", "  host: a\n"),
        ("tokens: &shared\n  main: LEAK\n", ""),
        # A name, and its value on a line below it.
        (
            "- name: DB_PASSWORD\n  value: LEAK\n- name: A\n  value: a\n",
            "- name: DB_PASSWORD\n- name: A\n  value: a\n",
        ),
        (
            "- name: DB_TOKEN\n  value: |\n    LEAK\n  x: 1\n",
            "- name: DB_TOKEN\n  x: 1\n",
        ),
        (
            "- name: DB_TOKEN\n- name: A\n  value: a\n",
            "- name: DB_TOKEN\n- name: A\n  value: a\n",
        ),
        ("<password>\n  LEAK\n</password>\n", ""),
        # Sections end at the next one.
        ("[secrets] # mine\nmain = LEAK\n\n[ui]\n", "\n[ui]\n"),
        ("[[app.tokens]]\nmain = LEAK\n[ui]\n", "[ui]\n"),
        ('[app."api-key".prod]\nmain = LEAK\n[ui]\n', "[ui]\n"),
        # A comment opens nothing.
        ("# password:\nx = 1\n", "# password:\nx = 1\n"),
        ("; tokens = [\nx = 1\n", "; tokens = [\nx = 1\n"),
    ],
)
def test_a_block_with_a_key_is_dropped_to_its_end_and_no_further(block, rest):
    kept = collect.clean_lines((block + "z = 9\n").splitlines(keepends=True))
    assert "".join(kept) == rest + "z = 9\n"


def test_json_loses_every_text_below_a_secret_name_and_nothing_else():
    removed = []
    cleaned = collect.clean_json(
        {
            "user": "ann",
            "maxTokens": 5,
            "useToken": True,
            "password": "",
            "client_secret": "LEAK",
            "npm_auth": "LEAK",
            "tokens": {"deep": [{"any": "LEAK", "port": 1}, "LEAK"], "off": None},
            "url": "https://ann:LEAK@git.example",
            "args": ["--token", "LEAK", "--fast", "--user", "ann", "--password=LEAK"],
            "after": [["--password", "LEAK"], "kept"],
            "env": [
                {"name": "DB_PASSWORD", "value": "LEAK"},
                {"name": "A", "value": "a"},
            ],
            "smtp": {"user": "ann", "pass": "LEAK", "bypass": "kept"},
        },
        removed,
    )
    assert cleaned == {
        "user": "ann",
        "maxTokens": 5,
        "useToken": True,
        "password": "",
        "tokens": {"deep": [{"port": 1}], "off": None},
        "args": ["--token", "--fast", "--user", "ann"],
        "after": [["--password"], "kept"],
        "env": [{"name": "DB_PASSWORD"}, {"name": "A", "value": "a"}],
        "smtp": {"user": "ann", "bypass": "kept"},
    }
    assert "LEAK" not in "".join(removed)
    assert {"client_secret", "npm_auth", "url"} <= set(removed)


def test_the_copies_keep_what_a_new_computer_needs(machine):
    same = {
        "app/plain.json": '{"b":1,   "a": "ü"}',
        "app/notes.md": "Set token=your-own-value first.\n",
        "app/run.py": "token = read_token()\npassword = None\nsecret: str = load(1)\n",
        "app/time.sh": "date -u +%Y-%m-%dT%H:%M:%SZ\necho 'login <token> <host>'\n",
        "app/more.py": 'password = f"{word}"\ntokens = [first, second]\n',
        "app/tool": '#!/bin/sh\nTOKEN="$(get-token)"\n',
        "app/plain.conf": "colour = blue\n",
    }
    for name, text in same.items():
        machine.write(name, text)
    machine.write("app/keys.json", '{"token": "LEAK", "name": "ü"}')
    machine.write("app/comments.json", '// mine\n{\n"token": "LEAK",\n"a": 1\n}\n')
    assert machine.run("app") == 0
    copied = machine.copied()
    assert json.loads(copied.pop("app/keys.json")) == {"name": "ü"}
    assert copied.pop("app/comments.json") == '// mine\n{\n"a": 1\n}\n'
    assert copied == same


def test_json_with_a_key_only_in_a_list_is_cleaned_too(machine):
    machine.write("a.json", '{"args": ["--token", "LEAK"], "tokens": ["LEAK"]}')
    machine.run("a.json")
    copied = json.loads(machine.copied()["a.json"])
    assert copied == {"args": ["--token"], "tokens": []}


def test_a_file_deep_in_a_folder_and_a_folder_listed_twice(machine):
    machine.write(".config/app/a", "x = 1\n")
    machine.write(".config/app/deep/b", "x = 2\n")
    machine.run(".config/app/a")
    assert machine.copied() == {".config/app/a": "x = 1\n"}
    machine.run(".config/app/a", ".config/app", ".config")
    assert machine.copied() == {
        ".config/app/a": "x = 1\n",
        ".config/app/deep/b": "x = 2\n",
    }


@pytest.mark.parametrize(
    "name, text",
    [
        ("run.py", 'x = 1\nPASSWORD = "LEAK"\n'),
        ("list.py", 'token = ["LEAK"]\n'),
        ("format.py", 'password = f"LEAK"\n'),
        ("bytes.py", "password = b'LEAK'\n"),
        ("typed.py", 'password: str = "LEAK"\n'),
        ("short.py", 'pwd = "LEAK"\n'),
        ("run.js", "const cfg = {apiKey: 'LEAK'}\n"),
        ("run.sh", "x=1\nexport API_TOKEN=LEAK\n"),
        ("run.ts", "fetch('https://ann:LEAK@git.example')\n"),
        ("run", "#!/bin/sh\nTOKEN=LEAK\n"),
        ("fish", "#!/usr/bin/fish\nset -gx API_TOKEN LEAK\n"),
        ("fetch.sh", "x=1\ncurl -s -u username:password https://git.example\n"),
        ("fetch2.sh", "curl -s \\\n  -u username:password \\\n  https://git.example\n"),
    ],
)
def test_a_program_with_a_key_is_left_out_whole(machine, capsys, name, text):
    # Without one line it could do something else.
    machine.write(f"app/{name}", text)
    machine.write("app/other", "x = 1\n")
    assert machine.run("app") == 0
    assert machine.copied() == {"app/other": "x = 1\n"}
    assert f"app/{name}" in capsys.readouterr().err
    assert (machine.home / "app" / name).read_text() == text


def test_a_read_only_file_or_folder_is_cleaned_and_refreshed(machine):
    machine.write("app/rc", "x = 1\ntoken = LEAK\n").chmod(0o400)
    machine.write("app/run.sh", "TOKEN=LEAK\n").chmod(0o500)
    folder = machine.home / "app"
    folder.chmod(0o500)
    try:
        for _ in range(2):  # the second run replaces the copies of the first
            assert machine.run("app/rc", "app") == 0
            assert machine.copied() == {"app/rc": "x = 1\n"}
        assert stat.S_IMODE((folder / "rc").stat().st_mode) == 0o400
        assert stat.S_IMODE(folder.stat().st_mode) == 0o500
    finally:
        folder.chmod(0o700)


def test_what_gitleaks_still_finds_is_left_out(machine, capsys):
    machine.write("app/notes.md", "FINDING and FINDING again\n")
    machine.write("app/old.conf", b"\xff\xfe FINDING")
    machine.write("app/fine.conf", "x = 1\n")
    assert machine.run("app") == 0
    assert machine.copied() == {"app/fine.conf": "x = 1\n"}
    err = capsys.readouterr().err
    assert "app/notes.md" in err and "app/old.conf" in err


def test_without_a_working_gitleaks_nothing_new_is_copied(machine):
    machine.write(".toolrc", "x = 1\n")
    machine.run(".toolrc")
    machine.write(".toolrc", "x = 2 FINDING\n")
    machine.monkeypatch.setenv("GITLEAKS_FAILS", "1")
    with pytest.raises(collect.subprocess.CalledProcessError):
        machine.run(".toolrc")
    assert machine.copied() == {".toolrc": "x = 1\n"}
    assert [path.name for path in machine.data.iterdir()] == ["recovery-settings"]


def test_each_run_replaces_the_copies(machine):
    machine.write("one", "x = 1\n")
    machine.write("two", "x = 2\n")
    machine.run("one", "~/two")
    assert machine.copied() == {"one": "x = 1\n", "two": "x = 2\n"}
    assert stat.S_IMODE(machine.data.stat().st_mode) == 0o700
    machine.write("two", "x = 3\n")
    machine.run("two")
    assert machine.copied() == {"two": "x = 3\n"}
    assert [path.name for path in machine.data.iterdir()] == ["recovery-settings"]


def test_a_missing_file_is_named_and_all_missing_keep_the_old_copies(machine, capsys):
    machine.write("one", "x = 1\n")
    assert machine.run("one", "gone") == 0
    assert "Not found: gone" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="previous copies are kept"):
        machine.run("gone")
    assert machine.copied() == {"one": "x = 1\n"}


@pytest.mark.parametrize("item", ["../outside", "app/../../outside", "/etc/hostname"])
def test_only_files_of_the_home_folder_can_be_listed(machine, item):
    (machine.home.parent / "outside").write_text("x = 1\n")
    machine.write("app/x", "x = 1\n")
    with pytest.raises(SystemExit, match="inside the home folder"):
        machine.run("app", item)
    assert not machine.copies.exists()


def test_links(machine):
    outside = machine.home.parent / "outside"
    outside.mkdir()
    (outside / "rc").write_text("x = 1\n")
    # A listed link into a dotfiles folder is copied as a file.
    (machine.home / ".toolrc").symlink_to(outside / "rc")
    # One inside a listed folder is not: it can point to something that nobody listed.
    machine.write("app/x", "x = 2\n")
    (machine.home / "app/file").symlink_to(outside / "rc")
    (machine.home / "app/folder").symlink_to(outside)
    machine.run(".toolrc", "app")
    assert machine.copied() == {".toolrc": "x = 1\n", "app/x": "x = 2\n"}
    assert not (machine.copies / ".toolrc").is_symlink()
    assert sorted(path.name for path in (machine.copies / "app").iterdir()) == ["x"]
    assert (outside / "rc").read_text() == "x = 1\n"


def test_the_crontab_is_copied_without_keys_and_kept_when_it_cannot_be_read(machine):
    machine.command(
        "crontab",
        "#!/bin/sh\n[ \"$1\" = -l ] || exit 9\necho '#!mine'\n"
        "echo '0 * * * * TOKEN=LEAK sync'\necho '5 * * * * sync'\n",
    )
    assert machine.run(crontab=True) == 0
    expected = {"crontab": "#!mine\n5 * * * * sync\n"}
    assert machine.copied() == expected
    machine.command("crontab", "#!/bin/sh\necho 'no crontab'\nexit 1\n")
    machine.write("one", "x = 1\n")
    assert machine.run("one", crontab=True) == 0
    assert machine.copied() == {**expected, "one": "x = 1\n"}
    # Turned off, it goes with the next run.
    machine.run("one")
    assert machine.copied() == {"one": "x = 1\n"}


def test_with_nothing_listed_nothing_is_touched(machine):
    assert machine.run() == 0
    assert not machine.data.exists()
