"""List marketplace plugin folders or resolve a focus selection."""

from __future__ import annotations

import sys

from plugin_checks import ROOT, plugin_dirs, report


def main(selection: str | None = None) -> int:
    errors: list[str] = []
    plugins = plugin_dirs(errors)
    if errors:
        return report(errors)

    if selection is None:
        for _, folder in plugins:
            print(folder.relative_to(ROOT).as_posix())
        return 0

    matches = {
        folder.relative_to(ROOT).as_posix()
        for name, folder in plugins
        if selection in {name, folder.name, folder.relative_to(ROOT).as_posix()}
    }
    if len(matches) != 1:
        print(f"no unique marketplace plugin named '{selection}'", file=sys.stderr)
        return 2
    print(matches.pop())
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
