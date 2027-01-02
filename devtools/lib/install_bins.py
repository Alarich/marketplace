#!/usr/bin/env python3
"""Install the pinned programs of devtools/lib/bins.json, which are no Python packages, into a cache folder.

install_bins.py --folder   print the folder. Its name changes with bins.json
install_bins.py install    download, verify and unpack what is not there yet
"""

from __future__ import annotations

import bz2
import hashlib
import http.client
import io
import json
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

BINS = Path(__file__).resolve().with_name("bins.json")
# downloads.rclone.org refuses the default one of urllib.
AGENT = {"User-Agent": "ai-dev-tools-devtools-install/1.0"}
SYSTEMS = {"linux": "linux", "darwin": "darwin"}
MACHINES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
TRIES = 3


def cache_folder() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    digest = hashlib.sha256(BINS.read_bytes()).hexdigest()[:12]
    return Path(cache) / "ai-dev-tools-dev" / f"bins-{digest}"


def this_platform() -> str:
    machine = platform.machine().lower()
    if sys.platform not in SYSTEMS or machine not in MACHINES:
        sys.exit(f"install_bins: no pinned programs for {sys.platform} on {machine}")
    return f"{SYSTEMS[sys.platform]}-{MACHINES[machine]}"


def download(url: str) -> bytes:
    request = urllib.request.Request(url, headers=AGENT)
    for attempt in range(TRIES):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except (OSError, http.client.HTTPException) as error:
            if attempt == TRIES - 1:
                sys.exit(f"install_bins: cannot download {url}: {error}")
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def unpack(archive: bytes, kind: str, binary: str) -> bytes:
    """The bytes of one program. Nothing else in the archive is written anywhere."""
    if kind == "bz2":
        return bz2.decompress(archive)
    if kind == "tar.gz":
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                if member.isfile() and PurePosixPath(member.name).name == binary:
                    content = tar.extractfile(member)
                    if content:
                        return content.read()
    elif kind == "zip":
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            for info in bundle.infolist():
                if not info.is_dir() and PurePosixPath(info.filename).name == binary:
                    return bundle.read(info)
    sys.exit(f"install_bins: no program {binary} in its {kind} archive")


def install(folder: Path) -> None:
    if (folder / "ready").is_file():
        return
    here = this_platform()
    folder.parent.mkdir(parents=True, exist_ok=True)
    # Filled elsewhere and moved, so that another checkout never uses half of it.
    part = Path(tempfile.mkdtemp(prefix=f"{folder.name}.", dir=folder.parent))
    try:
        for name, pin in json.loads(BINS.read_text(encoding="utf-8")).items():
            build = pin["platforms"][here]
            url = pin["url"].format(version=pin["version"], target=build["target"])
            archive = download(url)
            found = hashlib.sha256(archive).hexdigest()
            if found != build["sha256"]:
                sys.exit(
                    f"install_bins: wrong SHA-256 for {url}: {found}, not {build['sha256']}"
                )
            program = part / name
            program.write_bytes(unpack(archive, pin["format"], name))
            program.chmod(0o755)
        (part / "ready").touch()
        try:
            part.rename(folder)
        except OSError:
            # Another install was faster.
            if not (folder / "ready").is_file():
                raise
    finally:
        shutil.rmtree(part, ignore_errors=True)


def main(args: list[str]) -> int:
    if args == ["--folder"]:
        print(cache_folder())
    elif args == ["install"]:
        install(cache_folder())
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
