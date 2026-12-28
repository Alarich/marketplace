#!/usr/bin/env python3
"""Install a private Cargo compiler cache for this trusted developer account."""

import argparse
import fcntl
import hashlib
import io
import json
import os
import platform
import re
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

VERSION = "0.23.0"
DIGESTS = {
    "x86_64-unknown-linux-musl": "14a7dbbc66390341a5107c442d01e2c79b384d9730eaa5e480c7fbb75133fecb",
    "aarch64-unknown-linux-musl": "1fbb6f1e11cd2ffff123b448c45d4b436f79f308a7134a9f1bfb3f1138109007",
    "x86_64-apple-darwin": "39bb185430daf7bb3fce6e1ddc5be4d97a1cb6824031818d29a1e10ebd1ebf37",
    "aarch64-apple-darwin": "7fb58b9f629842d2922912ba81ef27b06c41f32e2b5b44db389b4a98da55753b",
}

# Executables from the verified archives, including installs with targetless stamps.
EXECUTABLES = {
    "x86_64-unknown-linux-musl": "6c3cd5513749fdeb4f53ccf5ac77aba3a4664388cd78807efbf65d9a9d239b28",
    "aarch64-unknown-linux-musl": "3d1332a811c82c7ec5a9007e511332e75a49b5c14094557631f7db161e76ba0a",
    "x86_64-apple-darwin": "3d91632b4b27224ae4b23e3914adc3db32ed4531d570df3639d79645c73b0e39",
    "aarch64-apple-darwin": "657d635e1250b2c427abdfd0dda5cfbbbb17201d4001e4b8cf57192d91046525",
}

WRAPPER = r"""#!/bin/sh
root=${0%/*}
# Keep probes and incremental compiles local. Never route a custom backend to our server.
case "${1##*/}" in
    rustc) ;;
    *) exec "$@" ;;
esac
case " $* " in
    *" - "*|*" -vV "*|*" incremental="*|*" -Cincremental="*) exec "$@" ;;
esac
if [ ! -x "$root/sccache" ] || [ ! -w "$root" ] ||
   [ "${CI+x}" != "CI_MODE" ] || env | grep -q '^SCCACHE_'; then
    exec "$@"
fi
# A copied Cargo home can contain another platform's executable.
IFS= read -r host 2>/dev/null < "$root/version" || exec "$@"
[ "$host" = "$(uname -sm)" ] || exec "$@"
# The server probes from outside the checkout, where rustup may have no default.
compiler=$(command -v "$1") || exec "$@"
rustup=${compiler%/*}/rustup
if [ "$compiler" -ef "$rustup" ]; then
    resolved=$("$rustup" which rustc 2>/dev/null) || exec "$@"
    [ -x "$resolved" ] || exec "$@"
    shift
    set -- "$resolved" "$@"
fi
export SCCACHE_SERVER_UDS="$root/socket" SCCACHE_DIR="$root/cache"
export SCCACHE_CACHE_SIZE=2G SCCACHE_CONF=/dev/null SCCACHE_IGNORE_SERVER_IO_ERROR=1
exec "$root/sccache" "$@"
"""


def native_target():
    arch = platform.machine().replace("arm64", "aarch64")
    system = {"Darwin": "apple-darwin", "Linux": "unknown-linux-musl"}
    target = f"{arch}-{system.get(platform.system())}"
    if target not in DIGESTS:
        raise ValueError(f"unsupported target {target}")
    return target


def binary():
    target = native_target()
    name = f"sccache-v{VERSION}-{target}"
    url = (
        f"https://github.com/mozilla/sccache/releases/download/v{VERSION}/{name}.tar.gz"
    )
    with urllib.request.urlopen(url, timeout=30) as response:
        data = response.read(64 << 20)
    if hashlib.sha256(data).hexdigest() != DIGESTS[target]:
        raise ValueError("sccache checksum mismatch")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        member = archive.extractfile(f"{name}/sccache")
        if member is None:
            raise ValueError("missing executable")
        return member.read()


def write(path, data, mode=0o600):
    if (
        path.is_file()
        and path.read_bytes() == data
        and path.stat().st_mode & 0o777 == mode
    ):
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(data)
        os.fchmod(handle.fileno(), mode)
    os.replace(handle.name, path)


def parse(text):
    # Older generated installers are repository-owned and can still select these interpreters.
    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    return tomllib.loads(text)


def merge(text, wrapper):
    original = parse(text)
    build = original.setdefault("build", {})
    if (
        not isinstance(build, dict)
        or {"rustc-wrapper", "rustc-workspace-wrapper"} & build.keys()
    ):
        return text, 0
    build["rustc-wrapper"] = str(wrapper)

    line = "rustc-wrapper = " + json.dumps(str(wrapper), ensure_ascii=False) + "\n"
    # Confirm the complete parsed result, including when a multiline string looks like a header.
    headers = re.finditer(
        r"""(?m)^[ \t]*\[\s*(?:build|"build"|'build')\s*\].*$""", text
    )
    for offset in [0, *(m.end() for m in headers)]:
        if offset and text[offset : offset + 1] == "\n":
            offset += 1
            insertion = line
        else:
            insertion = ("\n" if offset else "build.") + line
        candidate = text[:offset] + insertion + text[offset:]
        try:
            if parse(candidate) == original:
                return candidate, len(text[:offset].encode())
        except ValueError:
            continue
    raise ValueError("cannot safely extend Cargo build settings")


def configured_wrapper(data):
    build = parse(data.decode()).get("build")
    return build.get("rustc-wrapper") if isinstance(build, dict) else None


def moved_config(data, wrapper):
    """Remove only a generated line whose deletion changes exactly the stale setting."""
    text = data.decode()
    original = parse(text)
    build = original.get("build")
    if not isinstance(build, dict):
        return None
    value = build.pop("rustc-wrapper", None)
    if not isinstance(value, str) or value == str(wrapper):
        return None
    old = Path(value)
    if not old.is_absolute() or old.parts[-2:] != wrapper.parts[-2:]:
        return None
    line = "rustc-wrapper = " + json.dumps(value, ensure_ascii=False)
    pattern = r"(?m)^(?:build\.)?" + re.escape(line) + r"(?:\r?\n|$)"
    for match in re.finditer(pattern, text):
        candidate = text[: match.start()] + text[match.end() :]
        remaining = parse(candidate)
        remaining.setdefault("build", {})
        if remaining == original:
            return candidate.encode()
    return None


def configure(home, root, undo, ci):
    names = ("config", "config.toml")
    legacy, current = (home / name for name in names)
    if legacy.is_symlink() or current.is_symlink():
        raise ValueError("Cargo config is a symlink")
    if legacy.exists() and current.exists():
        raise ValueError("Both config and config.toml exist in Cargo home")
    path = legacy if legacy.exists() else current
    if path.exists() and not path.is_file():
        raise ValueError("Cargo config is not a regular file")
    before = path.read_bytes() if path.exists() else b""
    record = root / "install.json"
    wrapper = root / "rustc-cache"
    moved = moved_config(before, wrapper)
    if undo or moved is not None:
        if moved is not None:
            write(path, moved, path.stat().st_mode & 0o777)
            record.unlink(missing_ok=True)
        elif record.exists():
            saved = json.loads(record.read_text())
            if (
                saved["path"] not in names
                or saved["digest"] != hashlib.sha256(before).hexdigest()
            ):
                raise ValueError("Cargo config changed since setup")
            if saved["created"]:
                path.unlink()
            else:
                write(
                    path,
                    before[: saved["start"]] + before[saved["end"] :],
                    path.stat().st_mode & 0o777,
                )
            record.unlink()
        elif configured_wrapper(before) == str(wrapper):
            raise ValueError(
                f"Missing rollback record. Remove build.rustc-wrapper for {wrapper} from {path}"
            )
        if undo:
            return
        before = path.read_bytes() if path.exists() else b""
    merged, start = merge(before.decode(), wrapper)
    after = merged.encode()
    if after == before and configured_wrapper(before) != str(wrapper):
        print("Keeping existing Cargo wrapper")
        return
    if len(os.fsencode(root / "socket")) >= 104:
        raise ValueError("socket path too long")
    # Repair the compiler fallback even if the download is offline.
    write(wrapper, WRAPPER.replace("CI_MODE", "x" if ci else "").encode(), 0o700)
    exe = root / "sccache"
    stamp = root / "version"
    target = native_target()
    digest = EXECUTABLES[target]
    if not exe.is_file() or hashlib.sha256(exe.read_bytes()).hexdigest() != digest:
        stamp.unlink(missing_ok=True)
        data = binary()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("sccache executable checksum mismatch")
        write(exe, data, 0o700)
    elif not os.access(exe, os.X_OK):
        exe.chmod(0o700)
    host = f"{platform.system()} {platform.machine()}"
    write(stamp, f"{host}\n{VERSION} {target} {digest}\n".encode())
    if after != before:
        if (path.read_bytes() if path.exists() else b"") != before:
            raise ValueError("Cargo config changed since setup")
        saved = {
            "path": path.name,
            "digest": hashlib.sha256(after).hexdigest(),
            "created": not path.exists(),
            "start": start,
            "end": start + len(after) - len(before),
        }
        write(record, json.dumps(saved).encode())
        try:
            write(path, after, path.stat().st_mode & 0o777 if path.exists() else 0o600)
        except OSError:
            record.unlink()
            raise
    print(f"Cargo cache ready in {root}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--undo", action="store_true", help="restore unchanged Cargo configuration"
    )
    parser.add_argument(
        "--ci",
        action="store_true",
        help="use only in a dedicated, isolated CI Cargo home",
    )
    args = parser.parse_args()
    home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    if not home.is_absolute() or (
        args.ci and home.resolve() == (Path.home() / ".cargo").resolve()
    ):
        parser.error("use an absolute, separate CARGO_HOME for CI")
    if not args.undo and (
        ("CI" in os.environ) != args.ci
        or any(
            k in os.environ
            for k in (
                "RUSTC_WRAPPER",
                "CARGO_BUILD_RUSTC_WRAPPER",
                "RUSTC_WORKSPACE_WRAPPER",
                "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER",
            )
        )
    ):
        print("Keeping environment overrides or CI defaults")
        return
    root = home.resolve() / ("devtools-ci" if args.ci else "devtools-rust")
    try:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if (
            root.is_symlink()
            or root.stat().st_uid != os.getuid()
            or root.stat().st_mode & 0o077
        ):
            raise ValueError("need a private cache directory")
        with (root / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            configure(home, root, args.undo, args.ci)
    except (OSError, ValueError, ImportError, tarfile.TarError) as error:
        print(f"Rust cache unavailable: {error}")
        if args.undo:
            raise SystemExit(1) from error


if __name__ == "__main__":
    main()
