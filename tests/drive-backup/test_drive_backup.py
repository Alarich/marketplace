"""End-to-end tests: a temporary folder plays Google Drive; no real location is touched."""

import importlib.util
import fcntl
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2] / "drive-backup"
TOOL = PLUGIN / "bin/drive-backup"
STORES = PLUGIN.parent / "tests/fixtures/drive-backup"


@unittest.skipUnless(
    shutil.which("restic") and shutil.which("rclone"), "needs restic and rclone"
)
class DriveBackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src, self.drive = self.root / "src", self.root / "drive"
        for name, text in {
            "app/main.py": "print('hi')\n",
            "app/.env": "A=1\n",
            "app/node_modules/x/index.js": "x",
            "app/env/pyvenv.cfg": "home = /usr\n",
            "app/env/lib/python3.12/site-packages/big.py": "x",
            "rootvenv/pyvenv.cfg": "home = /usr\n",
            "rootvenv/mine.py": "mine\n",
            "app/target/CACHEDIR.TAG": "Signature: 8a477f597d28d172789f06886806bc55\n",
            "app/target/out.bin": "x",
            "app/dist/notes äö.txt": "keep\n",
        }.items():
            path = self.src / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (self.src / "app/main.py").chmod(0o755)
        (self.src / "app/link").symlink_to("main.py")
        self.secret = self.root / "home/.config/app/token"
        self.secret.parent.mkdir(parents=True)
        self.secret.write_text("s3cr3t-value\n")
        self.password_file = self.root / "state/password"
        self.password_file.parent.mkdir()
        self.password_file.write_text("test-password\n")
        self.password_file.chmod(0o600)
        self.env = {
            **os.environ,
            "HOME": str(self.root / "home"),
            "AI_DEV_TOOLS_CONFIG_HOME": str(self.root / "config"),
            "AI_DEV_TOOLS_DATA_HOME": str(self.root / "data"),
            "RESTIC_CACHE_DIR": str(self.root / "cache"),
            "RCLONE_CONFIG": str(self.root / "rclone.conf"),
        }
        self.config = self.root / "config/drive-backup/config.json"
        self.config.parent.mkdir(parents=True)
        self.settings: dict = {
            "remote": str(self.drive),
            "password_file": str(self.password_file),
            "sources": [str(self.src)],
            "private": {"sources": ["~/.conf*"]},
        }
        self.configure()
        # Empty stores that restic opens at once. Tests of a first backup call start_without_stores().
        for store, ready in (("repo", "repo"), ("private", "encrypted")):
            shutil.copytree(STORES / ready, self.drive / store)
            for folder in ("data", "index", "locks", "snapshots"):
                (self.drive / store / folder).mkdir()

    def test_growth_measures_each_repository_without_changing_it(self):
        def contents():
            return {p: p.read_bytes() for p in self.drive.rglob("*") if p.is_file()}

        original = contents()
        for flags, store in (([], "repo"), (["--private"], "private")):
            result = self.run_cmd(TOOL, *flags, "growth", "1")
            size = sum(
                len(v)
                for p, v in original.items()
                if p.is_relative_to(self.drive / store)
            )
            self.assertIn(f"Repository: {size:,} bytes", result.stdout)
            self.assertIn("budget reached", result.stdout)
        self.assertIn("budget unknown", self.run_cmd(TOOL, "growth").stdout)
        self.assertEqual(
            len(list((self.root / "data/drive-backup/growth").glob("*.lock"))), 2
        )
        self.run_cmd(TOOL, "growth", "-1", ok=False)
        self.run_cmd(TOOL, "growth", "1", "2", ok=False)
        self.assertEqual(original, contents())

    def start_without_stores(self):
        shutil.rmtree(self.drive)

    def configure(self, **changes):
        self.settings.update(changes)
        self.config.write_text(json.dumps(self.settings))

    def run_cmd(self, *args, ok=True):
        result = subprocess.run(
            [str(a) for a in args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def restore(self, *args, ok=True):
        return self.run_cmd("bash", self.drive / "restore.sh", *args, ok=ok)

    def test_scheduled_backup_after_plugin_move(self):
        # Model only the manager's reload and enable state. Run the actual
        # ExecStart against the local remote, never the user's systemd.
        home = self.root / "home"
        config = home / ".config/ai-dev-tools/drive-backup/config.json"
        config.parent.mkdir(parents=True)
        self.config.rename(config)
        del self.env["AI_DEV_TOOLS_CONFIG_HOME"]
        self.env["XDG_CONFIG_HOME"] = str(home / ".config")
        commands = self.root / "commands"
        commands.mkdir()
        self.env["PATH"] = f"{commands}{os.pathsep}{self.env['PATH']}"
        manager = commands / "systemctl"
        manager.write_text(
            """#!/bin/sh
set -eu
cd "$HOME"
case "$*" in
    "--user daemon-reload")
        mkdir -p loaded
        cp .config/systemd/user/*.service .config/systemd/user/*.timer loaded/
        ;;
    "--user enable --now drive-backup.timer")
        mkdir -p active
        ln -sf ../loaded/drive-backup.timer active/drive-backup.timer
        ;;
    "--user list-timers drive-backup.timer --no-pager") test -f active/drive-backup.timer ;;
    *) exit 2 ;;
esac
"""
        )
        manager.chmod(0o755)
        old = self.root / "previous"
        new = self.root / "new install"
        shutil.copytree(PLUGIN, old)
        shutil.copytree(PLUGIN, new)
        service = home / "loaded/drive-backup.service"
        timer = home / "active/drive-backup.timer"
        program = new / "bin/drive-backup"
        hook = new / "hooks/install-check"
        original = (old / "systemd/drive-backup.timer").read_text()
        (old / "systemd/drive-backup.timer").write_text(
            original.replace("OnUnitInactiveSec=1h", "OnUnitInactiveSec=2h")
        )
        self.run_cmd(old / "bin/drive-backup", "schedule")
        self.assertIn("OnUnitInactiveSec=2h", timer.read_text())
        self.assertIn("differ from", self.run_cmd(hook).stdout)
        shutil.rmtree(old)
        self.assertIn(str(old), service.read_text())
        self.assertIn("differ from", self.run_cmd(hook).stdout)

        # A client with hooks disabled can still repair the stale timer.
        hook.unlink()
        self.run_cmd(program, "schedule")
        self.assertEqual(list((home / "active").iterdir()), [timer])
        self.assertEqual(timer.read_text(), original)
        (line,) = re.findall(r"^ExecStart=(.+)$", service.read_text(), re.M)
        command = shlex.split(line)
        self.assertEqual(command, [str(program), "backup"])
        source = self.src / "app/main.py"
        source.write_text("updated after move\n")
        self.run_cmd(*command)
        dest = self.root / "restored"
        self.restore(dest)
        self.assertEqual(
            (dest / source.relative_to("/")).read_bytes(), source.read_bytes()
        )

    def test_wal_copy_in_the_same_encrypted_snapshot(self):
        source = self.src / "state" / "reading #1.db"
        source.parent.mkdir()
        stage = self.root / "data/drive-backup/sqlite-exports"
        self.configure(private={"sources": ["~/.conf*"], "sqlite": [str(source)]})
        self.assertIn(
            "protect private.sqlite", self.run_cmd(TOOL, "backup", ok=False).stderr
        )
        self.configure(exclude=[str(source.parent), str(stage)])
        with closing(sqlite3.connect(source)) as live:
            live.execute("PRAGMA journal_mode=WAL")
            live.execute("CREATE TABLE edits(n)")
            live.execute("INSERT INTO edits VALUES (42)")
            live.commit()
            live.execute("INSERT INTO edits VALUES (43)")
            self.run_cmd(TOOL, "--private", "dry-run")
            self.assertFalse(stage.exists())
            self.run_cmd(TOOL, "backup")
            self.assertFalse(stage.exists())
            self.assertNotIn(source.name, (self.drive / "CONTENTS.md").read_text())
            public = self.run_cmd(
                "restic",
                "--insecure-no-password",
                "-r",
                self.drive / "repo",
                "ls",
                "latest",
            )
            self.assertNotIn(source.name, public.stdout)
            self.run_cmd(
                TOOL, "--private", "get", "latest", self.secret, self.root / "secret"
            )
            dest = self.root / "restored"
            self.run_cmd(TOOL, "--private", "get", "latest", stage / source.name, dest)
            with closing(sqlite3.connect(dest / source.name)) as saved:
                self.assertEqual(
                    saved.execute("PRAGMA integrity_check").fetchall(), [("ok",)]
                )
                self.assertEqual(
                    saved.execute("SELECT n FROM edits").fetchall(), [(42,)]
                )
            self.configure(
                sources=[],
                private={
                    "sources": ["~/.conf*"],
                    "sqlite": [str(source)],
                    "exclude": ["*.db"],
                },
            )
            before = set((self.drive / "private/snapshots").iterdir())
            self.assertIn("excluded", self.run_cmd(TOOL, "backup", ok=False).stderr)
            self.assertEqual(set((self.drive / "private/snapshots").iterdir()), before)
            self.assertFalse(stage.exists())
            self.configure(private={"sqlite": [str(source)]})
            self.run_cmd(TOOL, "backup")
            stage.mkdir()
            (stage / "unfinished").write_text("another run")
            self.run_cmd(TOOL, "backup", ok=False)
            self.assertEqual((stage / "unfinished").read_text(), "another run")

        moved = source.rename(source.with_name("relocated.db"))
        source.symlink_to(moved)
        self.run_cmd(
            TOOL, "--private", "get", "latest", stage / source.name, self.root / "again"
        )
        self.run_cmd(TOOL, "--private", "dry-run", ok=False)

    def test_invalid_export_does_not_publish_a_private_snapshot(self):
        source = self.src / "bad.db"
        source.write_text("invalid")
        self.configure(sources=[], private={"sqlite": [str(source)]})
        failure = self.run_cmd(TOOL, "backup", ok=False)
        self.assertIn("entry 1", failure.stderr)
        self.assertIn(
            "SQLITE_NOTADB" if sys.version_info >= (3, 11) else "OperationalError",
            failure.stderr,
        )
        self.assertFalse((self.root / "data/drive-backup/sqlite-exports").exists())
        self.assertEqual(list((self.drive / "private/snapshots").iterdir()), [])

    def test_restore_brings_back_latest_state_without_reinstallables(self):
        self.run_cmd(TOOL, "backup")
        (self.src / "app/main.py").write_text("print('v2')\n")
        before = {p: p.read_bytes() for p in self.src.rglob("*") if p.is_file()}
        self.run_cmd(TOOL, "backup")
        # A browser download loses the executable bits.
        for tool in (self.drive / "tools").iterdir():
            tool.chmod(0o644)
        repo_before = sorted(
            (p, p.stat().st_mtime_ns) for p in (self.drive / "repo").rglob("*")
        )
        for index, extra in enumerate(([], ["--from", self.drive])):
            dest = self.root / f"out{index}"
            self.restore(*extra, dest)
            app = dest / self.src.relative_to("/") / "app"
            self.assertEqual((app / "main.py").read_text(), "print('v2')\n")
            self.assertTrue(os.access(app / "main.py", os.X_OK))
            self.assertEqual((app / ".env").read_text(), "A=1\n")
            self.assertEqual((app.parent / "rootvenv/mine.py").read_text(), "mine\n")
            self.assertEqual((app / "dist/notes äö.txt").read_text(), "keep\n")
            self.assertEqual(os.readlink(app / "link"), "main.py")
            for gone in (
                "node_modules",
                "env/lib/python3.12/site-packages",
                "target/out.bin",
            ):
                self.assertFalse((app / gone).exists(), gone)
        self.assertEqual(
            {p: p.read_bytes() for p in self.src.rglob("*") if p.is_file()}, before
        )
        self.assertEqual(
            sorted((p, p.stat().st_mtime_ns) for p in (self.drive / "repo").rglob("*")),
            repo_before,
        )

    def test_restore_refuses_a_folder_with_files(self):
        self.run_cmd(TOOL, "backup")
        dest = self.root / "busy"
        dest.mkdir()
        (dest / "mine.txt").write_text("mine")
        result = self.restore(dest, ok=False)
        self.assertIn("Refusing", result.stderr)
        self.assertEqual([p.name for p in dest.iterdir()], ["mine.txt"])
        self.assertEqual((dest / "mine.txt").read_text(), "mine")

    def test_system_tools_skip_bundled_copies(self):
        self.run_cmd(TOOL, "backup")
        contents = (self.drive / "CONTENTS.md").read_text()
        self.assertIn("restic: ", contents)
        self.assertIn("rclone: ", contents)
        marker = self.root / "touched"
        for name in ("restic", "rclone"):
            (self.drive / "tools" / name).write_text(
                f'#!/bin/sh\ntouch "{marker}"\nexit 1\n'
            )
        self.restore("--system-tools", "--check")
        dest = self.root / "system"
        self.restore("--system-tools", "--from", self.drive, dest)
        source = self.src / "app/main.py"
        self.assertEqual(
            (dest / source.relative_to("/")).read_bytes(), source.read_bytes()
        )
        commands = self.root / "commands"
        commands.mkdir()
        self.env["PATH"] = f"{commands}{os.pathsep}{self.env['PATH']}"
        for name in ("rclone", "restic"):
            broken = commands / name
            broken.write_text("#!/bin/sh\nexit 2\n")
            broken.chmod(0o755)
            failed = self.restore(
                "--system-tools", "--from", self.drive, "--list", ok=False
            )
            self.assertIn(f"working {name}", failed.stderr)
        self.assertFalse(marker.exists())

    def test_browser_download_restores_without_rclone(self):
        self.run_cmd(TOOL, "backup")
        # Zip round trip: loses executable bits and empty folders, like a Drive download.
        archive = shutil.make_archive(
            str(self.root / "my-backup-1"), "zip", self.root, "drive"
        )
        with zipfile.ZipFile(archive) as z:
            z.extractall(
                self.root / "download", [n for n in z.namelist() if not n.endswith("/")]
            )
        kit = self.root / "download/drive"
        (kit / "tools/rclone").unlink()
        bare = self.root / "bin"
        bare.mkdir()
        for name in ("bash", "dirname", "ls", "mktemp", "rm", "install", "sed"):
            program = shutil.which(name)
            assert program, f"{name} is not installed"
            (bare / name).symlink_to(program)
        self.env["PATH"] = str(bare)
        self.assertIsNone(shutil.which("rclone", path=str(bare)))
        self.run_cmd(bare / "bash", kit / "restore.sh", "--check")
        dest = self.root / "out"
        self.run_cmd(bare / "bash", kit / "restore.sh", dest)
        self.assertEqual(
            (dest / self.src.relative_to("/") / "app/main.py").read_text(),
            "print('hi')\n",
        )
        result = self.run_cmd(
            bare / "bash",
            kit / "restore.sh",
            "--from",
            "x:y",
            self.root / "o2",
            ok=False,
        )
        self.assertIn("needs rclone", result.stderr)
        # A file the download silently skipped must be noticed.
        snapshot = next((kit / "repo/snapshots").iterdir())
        moved = snapshot.rename(self.root / "snapshot")
        result = self.run_cmd(bare / "bash", kit / "restore.sh", "--check", ok=False)
        self.assertIn("Missing from this copy", result.stderr)
        moved.rename(snapshot)
        self.run_cmd(bare / "bash", kit / "restore.sh", "--check")
        next(p for p in (kit / "repo/data").rglob("*") if p.is_file()).unlink()
        self.run_cmd(bare / "bash", kit / "restore.sh", "--check", ok=False)

    def test_old_versions_and_deleted_files_can_be_found_and_copied_out(self):
        target = self.src / "app/[id] page.tsx"
        target.write_text("one")
        self.run_cmd(TOOL, "backup")
        times = (target.stat().st_atime_ns, target.stat().st_mtime_ns)
        target.write_text("two")  # same size and modification time
        os.utime(target, ns=times)
        self.run_cmd(TOOL, "backup")
        target.unlink()
        self.run_cmd(TOOL, "backup")
        listing = self.run_cmd(TOOL, "versions", target).stdout
        self.assertIn("not in the latest backup", listing)
        ids = [line.split()[0] for line in listing.splitlines()[1:]]
        self.assertEqual(len(ids), 2)
        for index, text in enumerate(("two", "one")):
            out = self.root / f"old{index}"
            self.run_cmd(TOOL, "get", ids[index], target, out)
            self.assertEqual([p.name for p in out.iterdir()], [target.name])
            self.assertEqual((out / target.name).read_text(), text)
        self.run_cmd(TOOL, "get", ids[0], target, self.root / "old0", ok=False)
        self.assertFalse(target.exists())
        self.run_cmd(TOOL, "get", ids[0], self.src / "app", self.root / "folder")
        self.assertTrue((self.root / "folder/app/main.py").exists())
        self.run_cmd(TOOL, "get", "latest", target, self.root / "gone", ok=False)
        self.run_cmd(TOOL, "versions", self.src / "never", ok=False)

    def test_deleted_source_is_skipped_and_stays_in_history(self):
        (self.root / "linked").symlink_to(self.src / "rootvenv")
        self.configure(
            sources=[
                f"{self.root}/gone",
                f"{self.root}/linked",
                f"{self.src}/app",
                f"{self.src}/rootvenv",
            ]
        )
        deleted = self.root / "gone"
        deleted.mkdir()
        (deleted / "note.txt").write_text("keep me\n")
        self.run_cmd(TOOL, "backup")
        shutil.rmtree(deleted)
        result = self.run_cmd(TOOL, "backup")
        self.assertIn(f"Skipped, no longer exists: {deleted}", result.stderr)
        found = self.run_cmd(TOOL, "versions", "*note.txt*").stdout
        self.assertIn("not in the latest backup; last seen", found)
        snapshot = found.splitlines()[1].split()[0]
        self.run_cmd(TOOL, "get", snapshot, deleted, self.root / "back")
        self.assertEqual(
            [p.read_text() for p in (self.root / "back").rglob("note.txt")],
            ["keep me\n"],
        )
        dest = self.root / "out"
        self.restore("--list", "--check")
        self.restore(
            "--include", self.src / "app/.env", "--include", self.src / "rootvenv", dest
        )
        self.assertTrue(
            (dest / self.src.relative_to("/") / "rootvenv/mine.py").exists()
        )
        self.assertTrue((dest / self.src.relative_to("/") / "app/.env").exists())
        self.assertFalse((dest / self.src.relative_to("/") / "app/main.py").exists())
        (self.root / "dangling").symlink_to(self.root / "gone")
        self.configure(sources=[f"{self.root}/link*", f"{self.root}/dangling"])
        result = self.run_cmd(TOOL, "backup")
        self.assertIn(f"Skipped, no longer exists: {self.root}/dangling", result.stderr)
        # A link is saved as a link, without what it points to.
        self.restore("--include", self.root / "linked", self.root / "o4")
        self.assertTrue(
            (self.root / "o4" / self.root.relative_to("/") / "linked").is_symlink()
        )
        self.restore(
            "--include", self.src / "rootvenv/mine.py", self.root / "o5", ok=False
        )
        self.restore("--include", self.src / "app/typo", self.root / "o3", ok=False)

    def test_private_backup_needs_only_the_password(self):
        self.start_without_stores()
        self.password_file.unlink()
        # Without a password the ordinary backup is still saved, and the run fails.
        self.assertIn("set-password", self.run_cmd(TOOL, "backup", ok=False).stderr)
        self.restore("--list")
        result = self.run_cmd(TOOL, "set-password")
        password = self.password_file.read_text().strip()
        self.assertNotIn(password, result.stdout + result.stderr)
        self.assertEqual(self.password_file.stat().st_mode & 0o777, 0o600)
        self.run_cmd(TOOL, "set-password", ok=False)
        self.run_cmd(TOOL, "backup")
        self.run_cmd(TOOL, "--private", "check", "100%")
        self.assertIn(
            "token", self.run_cmd(TOOL, "--private", "versions", "token").stdout
        )
        self.run_cmd(TOOL, "versions", "token", ok=False)
        # A new computer: no password file and no rclone setup, only the downloaded folder.
        self.password_file.unlink()
        dest = self.root / "new-pc"
        self.env["RESTIC_PASSWORD"] = "wrong"
        self.restore("--private", dest, ok=False)
        self.env["RESTIC_PASSWORD"] = password
        self.restore("--private", dest)
        self.assertEqual(
            (dest / self.secret.relative_to("/")).read_text(), "s3cr3t-value\n"
        )
        self.restore(self.root / "plain")
        self.assertFalse((self.root / "plain" / self.secret.relative_to("/")).exists())
        # Entering the existing password there: a wrong one is refused, the right one is stored.
        del self.env["RESTIC_PASSWORD"]
        for typed, ok in (("wrong", False), (password, True)):
            result = subprocess.run(
                [TOOL, "set-password"],
                env=self.env,
                input=typed + "\n",
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            self.assertEqual(self.password_file.exists(), ok)

    def test_rotating_checks_are_separate_and_resume_after_a_failure(self):
        self.run_cmd(TOOL, "backup")
        self.assertIn("pack group 1/20", self.run_cmd(TOOL, "check", "rotate").stdout)
        self.assertIn(
            "pack group 1/20", self.run_cmd(TOOL, "--private", "check", "rotate").stdout
        )
        group_dir = self.root / "data/drive-backup/check-groups"
        repo = self.drive / "repo"
        config = self.run_cmd(
            "restic", "-r", repo, "--insecure-no-password", "cat", "config"
        )
        state = group_dir / json.loads(config.stdout)["id"]
        self.assertEqual(state.read_text().strip(), "2")
        self.run_cmd(TOOL, "check")
        self.assertEqual(state.read_text().strip(), "2")
        with state.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn(
                "already running",
                self.run_cmd(TOOL, "check", "rotate", ok=False).stderr,
            )
        state.write_text("0")
        self.run_cmd(TOOL, "check", "rotate", ok=False)
        self.assertEqual(state.read_text(), "0")
        state.write_text("20")
        pack = next(p for p in (repo / "data").rglob("*") if p.is_file())
        hidden = self.root / "held"
        pack.rename(hidden)
        self.run_cmd(TOOL, "check", "rotate", ok=False)
        self.assertEqual(state.read_text(), "20")
        hidden.rename(pack)
        self.assertIn("pack group 20/20", self.run_cmd(TOOL, "check", "rotate").stdout)
        self.assertEqual(state.read_text().strip(), "1")
        self.assertIn(
            "pack group 2/20", self.run_cmd(TOOL, "--private", "check", "rotate").stdout
        )
        self.run_cmd(TOOL, "check", "rotate", "extra", ok=False)

    def test_rotating_check_reads_config_without_lock_and_stages_the_cursor_before_download(
        self,
    ):
        stub = self.root / "restic"
        folder = self.root / "data/drive-backup/check-groups"
        stub.write_text(
            "#!/bin/sh\n"
            'case " $* " in\n'
            '  *" --no-lock cat config "*) printf \'{"id":"%064d"}\\n\' 1 ;;\n'
            '  *" check --read-data-subset 1/20 "*) grep -qx 2 "$CURSORS"/tmp* ;;\n'
            "  *) exit 11 ;;\nesac\n"
        )
        stub.chmod(0o755)
        self.env["CURSORS"] = str(folder)
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        self.run_cmd(TOOL, "check", "rotate")
        self.assertEqual((folder / f"{1:064d}").read_text(), "2\n")
        self.assertFalse(list(folder.glob("tmp*")))

    def test_rotating_check_refuses_an_invalid_identity(self):
        stub = self.root / "restic"
        stub.write_text("#!/bin/sh\nprintf '%s\\n' '{\"id\":\"../outside\"}'\n")
        stub.chmod(0o755)
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        self.run_cmd(TOOL, "check", "rotate", ok=False)
        self.assertFalse((self.root / "data/drive-backup/check-groups").exists())

    def test_check_detects_corruption(self):
        self.run_cmd(TOOL, "backup")
        self.run_cmd(TOOL, "check", "100%")
        pack = next(p for p in (self.drive / "repo/data").rglob("*") if p.is_file())
        pack.chmod(0o644)
        data = bytearray(pack.read_bytes())
        data[10] ^= 0xFF
        pack.write_bytes(data)
        self.run_cmd(TOOL, "check", "100%", ok=False)

    def test_deleting_the_drive_folder_starts_a_new_full_backup(self):
        self.run_cmd(TOOL, "backup")
        shutil.rmtree(self.drive)
        self.run_cmd(TOOL, "backup")
        self.restore(self.root / "out")
        restored = self.root / "out" / self.src.relative_to("/")
        self.assertEqual((restored / "app/main.py").read_text(), "print('hi')\n")
        self.assertTrue((restored / "rootvenv/mine.py").exists())

    def test_dry_run_uploads_nothing(self):
        self.start_without_stores()
        self.run_cmd(TOOL, "dry-run")
        self.assertFalse(self.drive.exists())

    def test_restore_kit_describes_this_backup_without_keys(self):
        home = self.root / "home"
        files = {
            ".toolrc": "color=blue\napi_key=abc123\nrun --password hunter2\n",
            "tool/a.json": json.dumps(
                {
                    "maxTokens": 8192,
                    "token": "abc123",
                    "headers": {"X": "Bearer abcdefgh1234"},
                    "args": ["--api-key", "abc123", "--fast"],
                }
            ),
            "tool/b.json": json.dumps(
                {
                    "tokens": ["hunter2abc", 7],
                    "passwords": {"db": {"main": "hunter2abc"}, "port": 5432},
                    "command": "DB_PASSWORD=hunter2abc run",
                }
            ),
            "tool/c.conf": "password=2024!summer\npassword=2024,x\nmax_tokens=8192\n"
            'token_limit: "4096",\nuse_token = true\n',
            "tool/ok.sh": "#!/bin/sh\ntoken=$(get-token)\n",
            "tool/bad.sh": "#!/bin/sh\nPASSWORD=hunter2\n",
        }
        for name, text in files.items():
            (home / name).parent.mkdir(exist_ok=True)
            (home / name).write_text(text)
        script = self.config.parent / "recovery/setup.sh"
        script.parent.mkdir()
        script.write_text("echo mine\n")
        self.configure(
            exclude=["*.secretproject"],
            recovery={"settings": [".toolrc", "~/tool", "~/.absent"]},
        )
        self.run_cmd(TOOL, "backup")
        self.assertEqual(
            (self.drive / "recovery/settings/.toolrc").read_text(), "color=blue\n"
        )
        copies = self.drive / "recovery/settings/tool"
        self.assertEqual(
            json.loads((copies / "a.json").read_text()),
            {"maxTokens": 8192, "headers": {}, "args": ["--api-key", "--fast"]},
        )
        self.assertEqual(
            json.loads((copies / "b.json").read_text()),
            {"tokens": [7], "passwords": {"db": {}, "port": 5432}},
        )
        self.assertEqual(
            (copies / "c.conf").read_text(),
            'max_tokens=8192\ntoken_limit: "4096",\nuse_token = true\n',
        )
        self.assertEqual((copies / "ok.sh").read_text(), files["tool/ok.sh"])
        self.assertFalse((copies / "bad.sh").exists())
        self.assertEqual((self.drive / "recovery/setup.sh").read_text(), "echo mine\n")
        contents = (self.drive / "CONTENTS.md").read_text()
        for text in (str(self.src), "~/.conf*", "*.secretproject", "node_modules"):
            self.assertIn(text, contents)
        for name in ("RESTORE.md", "AGENT-SKILL.md"):
            text = (self.drive / name).read_text()
            self.assertIn(str(self.drive), text)
            self.assertNotIn("@REMOTE@", text)
            self.assertNotIn("@FOLDER@", text)
        # Turned off again: the copies leave Drive, the user's own script stays.
        self.configure(recovery={"settings": []})
        self.run_cmd(TOOL, "backup")
        self.assertFalse((self.drive / "recovery/settings").exists())
        self.assertTrue((self.drive / "recovery/setup.sh").exists())
        self.assertFalse((self.root / "data/drive-backup/recovery-settings").exists())

    def test_odd_folder_name_and_foreign_restic_settings(self):
        self.drive = self.root / "R&D | my backup"
        self.configure(remote=str(self.drive))
        self.env["RESTIC_PASSWORD"] = "of another repository"
        self.run_cmd(TOOL, "backup")
        text = (self.drive / "RESTORE.md").read_text()
        self.assertIn(f'--from "{self.drive}" ~/restored', text)
        self.assertIn('for z in "R&D | my backup"-*.zip', text)
        self.assertNotIn("@REMOTE@", text)

        # A bundled restic for another processor gives way to the installed one.
        (self.drive / "tools/restic").write_bytes(b"\x7fELF not for this computer")
        self.restore(self.root / "out")

        # A listing that fails keeps the previous list on Drive.
        listed = (self.drive / "snapshots-repo.txt").read_text()
        self.assertTrue(listed)
        commands = self.root / "commands"
        commands.mkdir()
        fake = commands / "rclone"
        fake.write_text(
            '#!/bin/sh\ncase "$1 $2" in "lsf "*snapshots) exit 1 ;; esac\n'
            f'exec "{shutil.which("rclone")}" "$@"\n'
        )
        fake.chmod(0o755)
        self.env["PATH"] = f"{commands}{os.pathsep}{os.environ['PATH']}"
        self.run_cmd(TOOL, "backup")
        self.assertEqual((self.drive / "snapshots-repo.txt").read_text(), listed)

    def test_settings_lines_below_a_secret_name_are_dropped(self):
        spec = importlib.util.spec_from_file_location(
            "collect_settings", TOOL.parent.parent / "collect_settings.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cases = {
            "a: 1\npasswords:\n  db: LEAK\n\n  x:\n    - LEAK\nb: 2\n": "a: 1\n\nb: 2\n",
            "tokens:\n- LEAK\nb: 2\n": "b: 2\n",
            "- secret: |\n    LEAK\n  user: ann\n": "  user: ann\n",
            '[ui]\nx = 1\n[app.secrets]\ndb = "LEAK"\n[end]\ny = 2\n': (
                "[ui]\nx = 1\n[end]\ny = 2\n"
            ),
            'tokens = [\n  "LEAK",\n]\nx = 1\n': "x = 1\n",
            'passwords = { db = "LEAK" }\nx = 1\n': "x = 1\n",
            'secret = """\nLEAK\n"""\nx = 1\n': "x = 1\n",
            'password = "2024 LEAK"\npassword = 2024 LEAK\nx = 1\n': "x = 1\n",
            "passphrase: LEAK\n": "",
        }
        for text, expected in cases.items():
            with self.subTest(text):
                kept = "".join(module.clean_lines(text.splitlines(keepends=True)))
                self.assertEqual(kept, expected)
        plain = (
            "# token: (see the docs\nmax_tokens = 5  # few\ntoken=$(pass show x)\n"
            "limits: { max_tokens: 5 }\n[[ -n $API_TOKEN ]]\nexport X=1\nTOKEN=\nY=2\n"
        )
        self.assertEqual(
            "".join(module.clean_lines(plain.splitlines(keepends=True))), plain
        )

    def test_doctor_needs_gitleaks_for_the_crontab_too(self):
        self.configure(recovery={"crontab": True})
        commands = self.root / "commands"
        commands.mkdir()
        for name in ("bash", "dirname", "readlink", "python3", "restic", "rclone"):
            program = shutil.which(name)
            assert program, f"{name} is not installed"
            (commands / name).symlink_to(program)
        self.env["PATH"] = str(commands)
        self.assertIn("install gitleaks", self.run_cmd(TOOL, "doctor", ok=False).stdout)

    def test_password_is_never_backed_up(self):
        self.start_without_stores()
        # The default place, inside a folder that both backups include.
        del self.settings["password_file"]
        data = self.root / "data/drive-backup"
        self.configure(sources=[str(self.root / "data")])
        self.settings["private"]["sources"].append(str(self.root / "data"))
        self.configure()
        data.mkdir(parents=True)
        (data / "notes").write_text("x")
        self.run_cmd(TOOL, "set-password")
        self.assertTrue((data / "password").exists())
        self.run_cmd(TOOL, "backup")
        for which in ([], ["--private"]):
            self.run_cmd(TOOL, *which, "versions", data / "notes")
            self.run_cmd(TOOL, *which, "versions", data / "password", ok=False)

    def test_default_password_place_is_left_out_when_another_is_used(self):
        # A copy at the default place must stay out even before the config names it.
        data = self.root / "data/drive-backup"
        data.mkdir(parents=True)
        (data / "password").write_text("test-password\n")
        (data / "notes").write_text("x")
        self.configure(sources=[str(self.root / "data")])
        self.run_cmd(TOOL, "backup")
        self.run_cmd(TOOL, "versions", data / "notes")
        self.run_cmd(TOOL, "versions", data / "password", ok=False)

    def test_config_commands(self):
        self.start_without_stores()
        self.run_cmd(TOOL, "doctor")
        self.assertIn(str(self.config), self.run_cmd(TOOL, "paths").stdout)
        self.run_cmd(TOOL, "init", ok=False)
        self.configure(colour="blue")
        self.assertIn(
            "unknown key ignored: colour", self.run_cmd(TOOL, "doctor").stdout
        )
        self.configure(sources="not a list")
        self.assertIn(
            "sources must be a list", self.run_cmd(TOOL, "backup", ok=False).stderr
        )
        self.config.unlink()
        self.assertIn(
            "drive-backup init", self.run_cmd(TOOL, "backup", ok=False).stderr
        )
        self.assertFalse(self.drive.exists())
        self.run_cmd(TOOL, "init")
        self.assertIn(
            "add at least one path", self.run_cmd(TOOL, "doctor", ok=False).stdout
        )
        self.run_cmd(TOOL, "backup", ok=False)
        self.assertFalse(self.drive.exists())
        # The documented example is valid and has no unknown keys.
        reference = PLUGIN / "skills/drive-backup/references/configuration.md"
        example = reference.read_text().split("```json\n")[1].split("```")[0]
        self.config.write_text(example)
        result = self.run_cmd(TOOL, "paths")
        self.assertIn("gdrive:my-backup", result.stdout)
        self.assertNotIn("unknown key", self.run_cmd(TOOL, "doctor", ok=False).stdout)

    def fake_rclone(self, fails):
        """Put an rclone first that fails for the calls that match a shell pattern."""
        commands = self.root / "commands"
        commands.mkdir(exist_ok=True)
        fake = commands / "rclone"
        fake.write_text(
            f'#!/bin/sh\ncase "$*" in {fails}) echo "no network" >&2; exit 1 ;; esac\n'
            f'exec "{shutil.which("rclone")}" "$@"\n'
        )
        fake.chmod(0o755)
        self.env["PATH"] = f"{commands}{os.pathsep}{os.environ['PATH']}"

    def saved(self, *options):
        """The snapshots of one backup."""
        listing = self.run_cmd(TOOL, *options, "snapshots").stdout.splitlines()
        return [line.split()[0] for line in listing if re.match(r"[0-9a-f]{8} ", line)]

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_an_unreadable_file_makes_the_run_fail_but_the_rest_is_saved(self):
        failures = self.root / "data/drive-backup/failures"
        failures.parent.mkdir(parents=True)
        failures.write_text("2\n")
        locked = self.src / "app/locked"
        locked.write_text("x")
        locked.chmod(0)
        result = self.run_cmd(TOOL, "backup", ok=False)
        self.assertIn("Backup incomplete", result.stderr)
        self.assertEqual(failures.read_text(), "2\n")
        self.run_cmd(TOOL, "versions", self.src / "app/main.py")
        # The encrypted backup and the restore kit still follow.
        self.assertEqual(len(self.saved("--private")), 1)
        self.restore("--list")
        locked.chmod(0o600)
        self.run_cmd(TOOL, "backup")
        self.assertFalse(failures.exists())

    def test_a_remote_that_cannot_be_reached_fails_and_starts_no_new_backup(self):
        self.start_without_stores()
        self.fake_rclone("*")
        self.run_cmd(TOOL, "backup", ok=False)
        self.password_file.unlink()
        # A new password could never open an encrypted backup that is there already.
        result = self.run_cmd(TOOL, "set-password", ok=False)
        self.assertIn("Cannot reach", result.stderr)
        self.assertEqual(list(self.password_file.parent.iterdir()), [])
        self.assertFalse(self.drive.exists())

    def test_a_failed_upload_of_the_restore_kit_fails_the_run_after_the_data(self):
        failures = self.root / "data/drive-backup/failures"
        failures.parent.mkdir(parents=True)
        failures.write_text("2\n")
        self.fake_rclone('"copy "*')
        self.run_cmd(TOOL, "backup", ok=False)
        self.assertEqual(failures.read_text(), "2\n")
        self.assertEqual(len(self.saved()), 1)
        self.assertEqual(len(self.saved("--private")), 1)

    def test_a_path_left_out_of_one_backup_is_still_in_the_other(self):
        keys = self.src / "app/keys"
        keys.mkdir()
        (keys / "id").write_text("k")
        self.configure(
            exclude=[str(keys)],
            private={
                "sources": [str(self.src / "app")],
                "exclude": [str(self.src / "app/main.py")],
            },
        )
        # A restic flag holds for this run only.
        self.run_cmd(TOOL, "backup", "--exclude", "*.txt")
        self.run_cmd(TOOL, "versions", keys / "id", ok=False)
        self.run_cmd(TOOL, "--private", "versions", keys / "id")
        self.run_cmd(TOOL, "versions", self.src / "app/main.py")
        self.run_cmd(TOOL, "--private", "versions", self.src / "app/main.py", ok=False)
        self.run_cmd(TOOL, "versions", "notes*", ok=False)
        self.run_cmd(TOOL, "backup")
        self.run_cmd(TOOL, "versions", "notes*")

    def test_password_in_a_folder_with_pattern_characters_is_never_backed_up(self):
        folder = self.root / "keys [a] * $x"
        folder.mkdir()
        for name in ("password", "password.new", "notes"):
            (folder / name).write_text("test-password\n")
        (folder / "$RECYCLE.BIN").mkdir()
        (folder / "$RECYCLE.BIN/old").write_text("x")
        (folder / "password").chmod(0o600)
        (self.root / "short").symlink_to(folder)
        self.configure(
            password_file=str(self.root / "short/password"),
            sources=[str(folder)],
            exclude=["$RECYCLE.BIN"],
            private={"sources": [str(folder)], "exclude": ["$RECYCLE.BIN"]},
        )
        self.run_cmd(TOOL, "backup")
        for which in ([], ["--private"]):
            found = self.run_cmd(TOOL, *which, "versions", "*o*").stdout
            self.assertIn(f"{folder}/notes", found)
            self.assertNotIn("password", found)
            self.assertNotIn("/old", found)

    def test_a_renamed_file_and_an_older_state_come_back(self):
        old, new = self.src / "app/[a] $x.txt", self.src / "app/new.txt"
        old.write_text("one")
        self.run_cmd(TOOL, "backup")
        old.rename(new)
        new.write_text("second")
        self.run_cmd(TOOL, "backup")
        listing = self.run_cmd(TOOL, "versions", old).stdout.splitlines()
        self.assertIn("not in the latest backup", listing[0])
        first = listing[1].split()[0]
        self.assertNotIn("not in the", self.run_cmd(TOOL, "versions", new).stdout)
        out = self.root / "back"
        self.run_cmd(TOOL, "get", first, old, out)
        self.assertEqual((out / old.name).read_text(), "one")
        result = self.run_cmd(TOOL, "get", first, new, self.root / "none", ok=False)
        self.assertIn("is not in version", result.stderr)
        # The same with only the folder on Drive.
        dest = self.root / "whole"
        self.restore("--snapshot", first, dest)
        app = dest / old.parent.relative_to("/")
        self.assertEqual((app / old.name).read_text(), "one")
        self.assertFalse((app / new.name).exists())
        dest = self.root / "part"
        self.restore("--snapshot", first, "--include", old, dest)
        self.assertEqual(
            [p.read_text() for p in dest.rglob("*") if p.is_file()], ["one"]
        )

    def test_get_never_writes_beside_other_files(self):
        self.run_cmd(TOOL, "backup")
        source = self.src / "app/main.py"
        for dest in (self.src / "app", self.root / "dangling"):
            if not dest.exists():
                dest.symlink_to(self.root / "nowhere")
            result = self.run_cmd(TOOL, "get", "latest", source, dest, ok=False)
            self.assertIn("Refusing", result.stderr)
        self.assertFalse((self.root / "nowhere").exists())
        # Without a folder it goes to a new one in the home folder.
        self.run_cmd(TOOL, "--private", "get", "latest", self.secret)
        (copy,) = (self.root / "home/restored").glob("*/token")
        self.assertEqual(copy.read_text(), "s3cr3t-value\n")

    def test_settings_that_cannot_be_refreshed_stop_neither_backup_nor_old_copies(self):
        (self.root / "home/.toolrc").write_text("x = 1\n")
        self.configure(recovery={"settings": [".toolrc"]})
        self.run_cmd(TOOL, "backup")
        (self.root / "home/.toolrc").unlink()
        result = self.run_cmd(TOOL, "backup")
        self.assertIn("Could not refresh the recovery settings", result.stderr)
        self.assertEqual(
            (self.drive / "recovery/settings/.toolrc").read_text(), "x = 1\n"
        )
        self.assertEqual(len(self.saved()), 2)

    def test_dry_run_adds_nothing_to_an_existing_backup(self):
        self.run_cmd(TOOL, "backup")
        before = sorted(p for p in self.drive.rglob("*") if p.is_file())
        (self.src / "app/more").write_text("x")
        self.run_cmd(TOOL, "dry-run")
        self.run_cmd(TOOL, "--private", "dry-run")
        self.assertEqual(
            sorted(p for p in self.drive.rglob("*") if p.is_file()), before
        )
        self.password_file.unlink()
        self.run_cmd(TOOL, "--private", "dry-run", ok=False)
        self.run_cmd(TOOL, "--private", "check", ok=False)


class TimerTests(unittest.TestCase):
    """The install-check hook and "schedule", with a systemctl that only records its calls."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "home"
        self.units = self.home / ".config/systemd/user"
        self.config = self.home / ".config/ai-dev-tools/drive-backup/config.json"
        self.config.parent.mkdir(parents=True)
        self.config.write_text("{}")
        commands = self.root / "commands"
        commands.mkdir()
        systemctl = commands / "systemctl"
        systemctl.write_text(f'#!/bin/sh\necho "$*" >>"{self.root}/calls"\n')
        systemctl.chmod(0o755)
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
        }
        self.plugin = self.copy("plugin")

    def copy(self, name):
        target = self.root / name
        shutil.copytree(PLUGIN, target, ignore=shutil.ignore_patterns("__pycache__"))
        return target

    def run_in(self, plugin, script, *args):
        result = subprocess.run(
            [str(plugin / script), *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def note(self, plugin):
        out = self.run_in(plugin, "hooks/install-check")
        if not out:
            return ""
        data = json.loads(out)
        output = data["hookSpecificOutput"]
        note = output["additionalContext"]
        self.assertEqual(output["hookEventName"], "SessionStart")
        # Codex rejects a note at the top level, and Copilot CLI reads only that.
        self.assertNotIn("additionalContext", data)
        self.env.update(CLAUDE_PLUGIN_ROOT="/p", COPILOT_PLUGIN_ROOT="/p")
        try:
            data = json.loads(self.run_in(plugin, "hooks/install-check"))
        finally:
            del self.env["CLAUDE_PLUGIN_ROOT"], self.env["COPILOT_PLUGIN_ROOT"]
        self.assertEqual(
            data, {"additionalContext": note, "hookSpecificOutput": output}
        )
        self.assertIn("without their consent", note)
        self.assertIn(f"'{plugin}/bin/drive-backup' schedule", note)
        return note

    def set_version(self, plugin, version):
        manifest = plugin / ".claude-plugin/plugin.json"
        manifest.write_text(json.dumps({"name": "drive-backup", "version": version}))

    def test_hook_offers_the_timer_until_it_matches(self):
        self.assertIn("is not installed", self.note(self.plugin))
        self.assertFalse(self.units.exists())
        self.run_in(self.plugin, "bin/drive-backup", "schedule")
        self.assertIn(
            f'ExecStart="{self.plugin}/bin/drive-backup" backup',
            (self.units / "drive-backup.service").read_text(),
        )
        self.assertIn(
            "enable --now drive-backup.timer", (self.root / "calls").read_text()
        )
        self.assertEqual(self.note(self.plugin), "")
        # Running it again changes nothing and leaves no copies.
        self.run_in(self.plugin, "bin/drive-backup", "schedule")
        self.assertEqual(len(list(self.units.iterdir())), 3)

        # An update that moves the plugin: offered, and the old units are kept.
        before = (self.units / "drive-backup.service").read_text()
        newer = self.copy("newer")
        self.set_version(self.plugin, "0.1.9")
        self.set_version(newer, "0.1.10")
        self.assertIn("differ from", self.note(newer))
        self.run_in(newer, "bin/drive-backup", "schedule")
        self.assertEqual(self.note(newer), "")
        (kept,) = self.units.glob("drive-backup.service.bak-*")
        self.assertEqual(kept.read_text(), before)
        self.assertEqual(list(self.units.glob("*.new")), [])

        (self.units / "drive-backup.timer").unlink()
        self.assertIn("differ from", self.note(newer))

    def test_hook_accepts_a_working_copy_at_the_same_or_newer_version(self):
        other = self.copy("other client")
        self.run_in(other, "bin/drive-backup", "schedule")
        self.assertEqual(self.note(self.plugin), "")

        self.set_version(self.plugin, "0.1.9")
        self.set_version(other, "0.1.10")
        self.assertEqual(self.note(self.plugin), "")
        self.set_version(other, "unknown")
        self.assertIn("differ from", self.note(self.plugin))
        self.set_version(other, "0.1.10")
        program = other / "bin/drive-backup"
        program.chmod(0o644)
        self.assertIn("differ from", self.note(self.plugin))
        program.chmod(0o755)
        (self.units / "drive-backup-alert.service").write_text("broken")
        self.assertIn("differ from", self.note(self.plugin))
        self.run_in(other, "bin/drive-backup", "schedule")
        program.unlink()
        self.assertIn("differ from", self.note(self.plugin))

    def test_hook_is_silent_when_it_cannot_or_need_not_help(self):
        self.config.unlink()  # setup-check asks instead
        self.assertEqual(self.note(self.plugin), "")
        self.config.write_text("{}")
        self.assertEqual(self.note(self.copy("it's & odd")), "")
        self.units.mkdir(parents=True)
        os.mkfifo(self.units / "drive-backup.service")
        self.assertEqual(self.note(self.plugin), "")
        del self.env["HOME"]
        self.assertEqual(self.note(self.plugin), "")

    def test_units_follow_the_xdg_folder(self):
        self.env["XDG_CONFIG_HOME"] = str(self.root / "xdg")
        self.run_in(self.plugin, "bin/drive-backup", "schedule")
        units = self.root / "xdg/systemd/user"
        self.assertEqual(len(list(units.iterdir())), 3)
        self.assertFalse(self.units.exists())
        self.assertEqual(self.note(self.plugin), "")
        # A failed run reaches the alert only through a unit that is installed.
        service = (units / "drive-backup.service").read_text()
        (alert,) = re.findall(r"^OnFailure=(.+)$", service, re.M)
        self.assertIn(
            f'"{self.plugin}/bin/drive-backup" alert', (units / alert).read_text()
        )

    def test_schedule_fails_when_systemd_refuses(self):
        (self.root / "commands/systemctl").write_text(
            '#!/bin/sh\ncase "$*" in *enable*) exit 1 ;; esac\n'
        )
        result = subprocess.run(
            [str(self.plugin / "bin/drive-backup"), "schedule"],
            env=self.env,
            capture_output=True,
            timeout=30,
        )
        self.assertNotEqual(result.returncode, 0)


class RestoreOptionTests(unittest.TestCase):
    """What restore.sh refuses before it needs restic or a backup."""

    def test_wrong_options_and_a_link_as_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "dest"
            dangling = Path(temp) / "dangling"
            dangling.symlink_to(Path(temp) / "nowhere")
            for args, status in (
                ([], 2),
                (["--wipe", dest], 2),
                ([dest, dest], 2),
                (["--include", "app/main.py", dest], 2),
                (["--include"], 2),
                ([dangling], 1),
            ):
                with self.subTest(args):
                    result = subprocess.run(
                        ["bash", str(PLUGIN / "kit/restore.sh"), *map(str, args)],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertFalse(dest.exists())


class AlertTests(unittest.TestCase):
    """scripts/alert with a notify-send and a journal that only play their part."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.commands = self.root / "commands"
        self.commands.mkdir()
        self.command("systemctl", "echo 1234")
        self.command("journalctl", "echo 'some error'")
        self.command("notify-send", f'printf "%s\\n" "$*" >>"{self.root}/shown"')

    def command(self, name, text):
        (self.commands / name).write_text(f"#!/bin/sh\n{text}\n")
        (self.commands / name).chmod(0o755)

    def alert(self, *args, ok=True):
        """Run it after a failed backup and return the notifications it showed."""
        shown = self.root / "shown"
        shown.unlink(missing_ok=True)
        path = f"{self.commands}{os.pathsep}{os.environ['PATH']}"
        result = subprocess.run(
            ["bash", str(PLUGIN / "scripts/alert"), str(self.state), *args],
            env={**os.environ, "PATH": path},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return shown.read_text().splitlines() if shown.exists() else []

    def test_the_third_failure_in_a_row_and_then_one_a_day_are_shown(self):
        shown = [number for number in range(1, 50) if self.alert()]
        self.assertEqual(shown, [3, 24, 48])

    def test_a_notification_that_fails_is_tried_again_after_the_next_failure(self):
        self.alert()
        self.alert()
        self.command("notify-send", "exit 1")
        self.alert(ok=False)
        self.command("notify-send", f'echo "$*" >>"{self.root}/shown"')
        (text,) = self.alert()
        self.assertIn("3 backups in a row have failed", text)
        self.assertEqual(self.alert(), [])

    def test_an_expired_sign_in_is_named(self):
        self.state.mkdir()
        (self.state / "failures").write_text("2\n")
        self.command(
            "journalctl",
            'case "$*" in *=1234*) echo \'oauth2: "invalid_grant"\' ;; esac',
        )
        (text,) = self.alert()
        self.assertIn("rclone config reconnect", text)

    @unittest.skipIf(os.geteuid() == 0, "root can write everywhere")
    def test_a_count_that_cannot_be_saved_warns_every_time(self):
        self.state.mkdir()
        self.state.chmod(0o500)
        self.assertEqual((len(self.alert()), len(self.alert())), (1, 1))

    def test_a_test_notification_does_not_count(self):
        (text,) = self.alert("--now")
        self.assertIn("Test", text)
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
