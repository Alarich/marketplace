"""Rust setup in disposable Cargo homes, with a synthetic release archive."""

import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "devtools-kit/kit/lib/rust_cache.py"


@pytest.fixture
def cache(monkeypatch):
    spec = importlib.util.spec_from_file_location("rust_cache", SOURCE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for key in list(os.environ):
        if key.startswith(("RUSTC_", "CARGO_BUILD_", "SCCACHE_")) or key == "CI":
            monkeypatch.delenv(key)
    monkeypatch.setattr(sys, "argv", ["install"])
    with tempfile.TemporaryDirectory() as name:
        home = Path(name).resolve()
        monkeypatch.setenv("CARGO_HOME", str(home))
        monkeypatch.setattr(module.platform, "machine", lambda: "arm64")
        monkeypatch.setattr(module.platform, "system", lambda: "Darwin")
        target = "aarch64-apple-darwin"
        blob = io.BytesIO()
        with tarfile.open(fileobj=blob, mode="w:gz") as archive:
            script = b'#!/bin/sh\necho "$SCCACHE_SERVER_UDS $SCCACHE_CACHE_SIZE $SCCACHE_DIR"\n'
            item = tarfile.TarInfo(f"sccache-v{module.VERSION}-{target}/sccache")
            item.size = len(script)
            archive.addfile(item, io.BytesIO(script))
        data = blob.getvalue()
        monkeypatch.setattr(
            module.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(data)
        )
        module.DIGESTS[target] = hashlib.sha256(data).hexdigest()
        module.EXECUTABLES[target] = hashlib.sha256(script).hexdigest()
        uname = home / "uname"
        uname.write_text("#!/bin/sh\necho Darwin arm64\n")
        uname.chmod(0o700)
        monkeypatch.setenv("PATH", str(home) + os.pathsep + os.environ["PATH"])
        yield module, home, home / "devtools-rust"


def test_generate(repo):
    repo.write("fixtures/Cargo.toml")
    repo.write("nested/.git")
    repo.write("nested/Cargo.toml")
    assert repo.install().returncode == 0
    assert not (repo.root / "devtools/install").exists()
    repo.write("backend/rust/Cargo.toml")
    assert repo.install().returncode == 0
    assert (repo.root / "devtools/lib/rust_cache.py").exists()
    assert not (repo.root / "devtools/install").exists()
    assert repo.validate().returncode == 0
    (repo.root / ".agents/skills/devtools/SKILL.md").unlink()
    assert repo.install().returncode == 0
    assert repo.install().returncode == 0
    assert repo.run("devtools/install", "--help").returncode == 0
    assert repo.validate().returncode == 0
    manual = repo.root / ".agents/skills/devtools/SKILL.md"
    manual.unlink()
    repo.write("devtools/install", "mine")
    assert repo.install().returncode == 0
    assert (repo.root / "devtools/install").read_text() == "mine"
    assert "Run `python3 devtools/lib/rust_cache.py`" in manual.read_text()
    assert "Run `devtools/install`" not in manual.read_text()


@pytest.mark.parametrize(
    "filename,text",
    [
        ("config.toml", None),
        ("config.toml", "[build]"),
        ("config", "# old\r\n[net]\r\noffline=true\r\n[build] # ours\r\njobs=3"),
        ("config.toml", "build.jobs = 3\n"),
    ],
)
def test_install_and_undo(cache, filename, text, monkeypatch):
    module, home, root = cache
    config = home / filename
    if text:
        config.write_bytes(text.encode())
    module.main()
    before = config.read_bytes()
    assert before.count(b"rustc-wrapper") == 1
    monkeypatch.setattr(module, "binary", lambda: pytest.fail("downloaded twice"))
    module.main()
    assert config.read_bytes() == before
    wrapper = root / "rustc-cache"
    compiler = home / "rustc"
    compiler.write_text("#!/bin/sh\necho local\nexit 7\n")
    compiler.chmod(0o700)

    def run(arg="file.rs", **env):
        return subprocess.run(
            [wrapper, compiler, arg],
            env={**os.environ, **env},
            capture_output=True,
            text=True,
        )

    assert run().stdout.strip() == f"{root}/socket 2G {root}/cache"
    assert (
        run(CI="1").returncode
        == run(SCCACHE_DIR="custom").returncode
        == run("-Cincremental=yes").returncode
        == 7
    )
    (root / "sccache").unlink()
    assert run().returncode == 7
    sys.argv.append("--undo")
    config.write_bytes(before + b"\n# edit")
    with pytest.raises(SystemExit):
        module.main()
    config.write_bytes(before)
    module.main()
    module.main()
    assert (config.read_bytes().decode() if config.exists() else None) == text


def test_overrides_and_failures(cache, monkeypatch):
    module, home, root = cache
    monkeypatch.setenv("RUSTC_WRAPPER", "")
    module.main()
    assert not root.exists()
    monkeypatch.delenv("RUSTC_WRAPPER")
    config = home / "config.toml"
    for text in ['build.rustc-wrapper="mine"', "build = {jobs=1}", "invalid ="]:
        config.write_text(text)
        module.main()
        assert config.read_text() == text
    config.unlink()
    config.symlink_to(home / "missing")
    module.main()
    assert config.is_symlink()
    config.unlink()
    module.DIGESTS["aarch64-apple-darwin"] = "invalid"
    module.main()
    assert not config.exists()
    monkeypatch.setattr(module.platform, "machine", lambda: "unsupported")
    module.main()
    assert not config.exists()
    root.chmod(0o755)
    module.main()
    assert not config.exists()
    monkeypatch.setenv("CARGO_HOME", "relative")
    with pytest.raises(SystemExit):
        module.main()


def test_ci(cache, monkeypatch):
    module, home, root = cache
    monkeypatch.setenv("CI", "1")
    module.main()
    assert not root.exists()
    sys.argv.append("--ci")
    module.main()
    assert str(home / "devtools-ci") in (home / "config.toml").read_text()


def test_edit_during_download(cache, monkeypatch):
    module, home, root = cache
    config = home / "config.toml"

    data = module.binary()

    def concurrent_edit():
        config.write_text("# another edit")
        return data

    monkeypatch.setattr(module, "binary", concurrent_edit)
    module.main()
    assert config.read_text() == "# another edit"
    assert not (root / "install.json").exists()
    write = module.write

    def fail_config(path, *args):
        if path == config:
            raise OSError("read only")
        write(path, *args)

    monkeypatch.setattr(module, "write", fail_config)
    module.main()
    assert not (root / "install.json").exists()
    assert config.read_text() == "# another edit"


def test_long_socket(cache, monkeypatch):
    module, home, _ = cache
    home = home / ("x" * 105)
    monkeypatch.setenv("CARGO_HOME", str(home))
    module.main()
    assert not (home / "config.toml").exists()


def test_deleted_install_and_manual_rollback(cache, monkeypatch, capsys):
    module, home, root = cache
    module.main()
    config = home / "config.toml"
    before = config.read_bytes()
    shutil.rmtree(root)
    sys.argv.append("--undo")
    with pytest.raises(SystemExit):
        module.main()
    assert "Missing rollback record" in capsys.readouterr().out
    sys.argv.pop()
    with monkeypatch.context() as offline:

        def fail():
            raise OSError("offline")

        offline.setattr(module, "binary", fail)
        module.main()
        assert os.access(root / "rustc-cache", os.X_OK)
    module.main()
    assert os.access(root / "sccache", os.X_OK)
    assert config.read_bytes() == before
    config.write_text("# manual rollback\n")
    module.main()
    config.write_text("# another manual rollback\n")
    module.main()
    assert "rustc-wrapper" in config.read_text()
    sys.argv.append("--undo")
    module.main()
    assert config.read_text() == "# another manual rollback\n"


def test_checkout_only_rustup(cache, monkeypatch):
    module, home, root = cache
    module.main()
    project = home / "project"
    project.mkdir()
    proxy = home / "rustup"
    proxy.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = which ] && [ "$2" = rustc ]; then\n'
        "    cat rust-toolchain || exit 1\n"
        "else\n"
        "    test -f rust-toolchain || exit 9\n"
        "    echo local\n"
        "fi\n"
    )
    proxy.chmod(0o700)
    compiler = home / "rustc"
    compiler.symlink_to(proxy)
    real = project / "tool chain" / "rustc"
    real.parent.mkdir()
    real.write_text('#!/bin/sh\nprintf "selected %s\\n" "$1"\n')
    real.chmod(0o700)
    selection = project / "rust-toolchain"
    selection.write_text(str(real))
    (root / "sccache").write_text('#!/bin/sh\ncd / || exit 1\nexec "$@"\n')
    monkeypatch.setenv("PATH", str(home) + os.pathsep + os.environ["PATH"])

    def run(command):
        return subprocess.check_output(
            [root / "rustc-cache", command, "my crate"], cwd=project, text=True
        )

    assert run("rustc") == run(compiler) == "selected my crate\n"
    selection.write_text("/nonexistent/compiler")
    assert run(compiler) == "local\n"
    compiler.unlink()
    compiler.write_text("#!/bin/sh\necho explicit\n")
    compiler.chmod(0o700)
    selection.write_text(str(real))
    assert run(compiler) == "explicit\n"


def test_installer_finds_existing_python(repo):
    repo.write("Cargo.toml")
    (repo.root / ".agents/skills/devtools/SKILL.md").unlink()
    assert repo.install().returncode == 0
    tools = repo.root / "tools"
    no_toml_python = """#!/bin/sh
if [ "$1" = -c ]; then
    case "$2" in
        *version_info*) exit 0 ;;
        *) exit 1 ;;
    esac
fi
echo no-toml
"""
    old_python = """#!/bin/sh
if [ "$1" = -c ]; then
    case "$2" in
        *version_info*) exit 1 ;;
        *) exit 0 ;;
    esac
fi
echo too-old
"""
    repo.write("tools/python3", no_toml_python, 0o755)
    repo.write("tools/python3.11", old_python, 0o755)
    (tools / "dirname").symlink_to(shutil.which("dirname") or "/usr/bin/dirname")

    setup = repo.run("devtools/install", PATH=str(tools))
    undo = repo.run("devtools/install", "--undo", PATH=str(tools))
    assert setup.returncode == 0
    assert undo.returncode == 1
    assert setup.stdout == undo.stdout == ""
    assert "Python 3.11+ or Python 3.9+ with tomli is required" in setup.stderr
    assert undo.stderr == setup.stderr

    def run():
        result = repo.run("devtools/install", "--undo", PATH=str(tools))
        assert result.returncode == 0
        return result.stdout.strip()

    repo.write(
        "tools/uv",
        """#!/bin/sh
[ "$*" = "python find --no-python-downloads >=3.11" ] || exit 1
echo "$PATH/new python"
""",
        0o755,
    )
    repo.write(
        "tools/new python", '#!/bin/sh\n[ "$1" = -c ] && exit 0\necho "uv $*"\n', 0o755
    )
    assert run() == f"uv {repo.root}/devtools/lib/rust_cache.py --undo"
    repo.write("tools/python3.14", old_python, 0o755)
    repo.write(
        "tools/python3.11", '#!/bin/sh\n[ "$1" = -c ] && exit 0\necho path\n', 0o755
    )
    assert run() == "path"
    repo.write(
        "tools/python3",
        """#!/bin/sh
if [ "$1" = -c ]; then
    [ "$2" != 'import tomllib' ]
    exit $?
fi
echo default
""",
        0o755,
    )
    assert run() == "default"


@pytest.mark.parametrize("copy_only", [False, True])
@pytest.mark.parametrize("undo", [False, True])
def test_moved_cargo_home(cache, monkeypatch, copy_only, undo):
    module, home, root = cache
    original = b"[build]\njobs=2\n" if copy_only else b"# original\n"
    (home / "config.toml").write_bytes(original)
    module.main()
    new = home / "new"
    new.mkdir()
    config = new / "config.toml"
    (home / "config.toml").rename(config)
    if not copy_only:
        root.rename(new / root.name)
    monkeypatch.setenv("CARGO_HOME", str(new))
    if not undo:
        module.main()
        wrapper = new / root.name / "rustc-cache"
        assert module.configured_wrapper(config.read_bytes()) == str(wrapper)
        assert os.access(wrapper, os.X_OK)
    sys.argv.append("--undo")
    module.main()
    assert config.read_bytes() == original


@pytest.mark.parametrize("undo", [False, True])
@pytest.mark.parametrize("initial", [b"", b"[build]\njobs=3\n"])
def test_move_after_edit(cache, monkeypatch, undo, initial):
    module, home, root = cache
    config = home / "config.toml"
    if initial:
        config.write_bytes(initial)
    module.main()
    new = home / "new"
    new.mkdir()
    edited = b"# keep me\n" + config.read_bytes() + b"[net]\noffline=true\n"
    moved = new / config.name
    moved.write_bytes(edited)
    root.rename(new / root.name)
    monkeypatch.setenv("CARGO_HOME", str(new))
    if not undo:
        module.main()
        assert module.configured_wrapper(moved.read_bytes()) == str(
            new / root.name / "rustc-cache"
        )
    sys.argv.append("--undo")
    module.main()
    assert moved.read_bytes() == b"# keep me\n" + initial + b"[net]\noffline=true\n"


def test_native_stamp_and_foreign_fallback(cache, monkeypatch):
    module, home, root = cache
    module.main()
    stamp = root / "version"
    exe = root / "sccache"
    native = exe.read_bytes()
    stamp.write_text(module.VERSION + hashlib.sha256(native).hexdigest())
    exe.chmod(0o600)
    with monkeypatch.context() as offline:
        offline.setattr(module, "binary", lambda: pytest.fail("native redownload"))
        module.main()
    assert stamp.read_text().startswith("Darwin arm64\n")
    compiler = home / "rustc"
    compiler.write_text("#!/bin/sh\necho local\n")
    compiler.chmod(0o700)

    def run():
        return subprocess.check_output(
            [root / "rustc-cache", compiler, "src.rs"], text=True
        )

    assert "socket" in run()
    (home / "uname").write_text("#!/bin/sh\necho Linux x86_64\n")
    assert run() == "local\n"
    (home / "uname").write_text("#!/bin/sh\necho Darwin arm64\n")
    exe.write_text("#!/bin/sh\nexit 9\n")
    with monkeypatch.context() as offline:

        def unavailable():
            raise OSError("offline")

        offline.setattr(module, "binary", unavailable)
        module.main()
        assert run() == "local\n"
        offline.setattr(module, "binary", lambda: b"bad")
        module.main()
        assert run() == "local\n"
    module.main()
    assert exe.read_bytes() == native
    assert "socket" in run()


def test_moved_config_ignores_lookalikes(cache):
    module, home, root = cache
    wrapper = root / "rustc-cache"
    line = f'build.rustc-wrapper = "{home}/old/devtools-rust/rustc-cache"'
    note = f'note = """\n{line}\n"""\n'
    assert module.moved_config((note + line + "\n").encode(), wrapper) == note.encode()
    assert module.moved_config((line + " # custom\n").encode(), wrapper) is None


@pytest.mark.parametrize(
    "old,new", [("config", "config.toml"), ("config.toml", "config")]
)
def test_undo_renamed_config(cache, old, new):
    module, home, root = cache
    source, target = home / old, home / new
    original = b"# keep\r\n[build]\r\njobs=3"
    source.write_bytes(original)
    module.main()
    source.rename(target)
    installed = target.read_bytes()
    record = root / "install.json"
    saved = record.read_bytes()
    sys.argv.append("--undo")

    def refused():
        before = target.read_bytes()
        with pytest.raises(SystemExit):
            module.main()
        assert target.read_bytes() == before
        assert record.read_bytes() == saved

    target.write_bytes(installed + b"\n# edited")
    refused()
    target.write_bytes(installed)
    source.write_bytes(installed)
    refused()
    assert source.read_bytes() == installed
    source.unlink()
    source.symlink_to(home / "missing")
    refused()
    source.unlink()
    other = target.rename(home / "other")
    target.symlink_to(other)
    refused()
    target.unlink()
    other.rename(target)
    module.main()
    assert target.read_bytes() == original
    assert not source.exists() and not record.exists()


def test_undo_renamed_generated_config(cache):
    module, home, _ = cache
    module.main()
    (home / "config.toml").rename(home / "config")
    sys.argv.append("--undo")
    module.main()
    assert not (home / "config").exists()
    assert not (home / "config.toml").exists()
