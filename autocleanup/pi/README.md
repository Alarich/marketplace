# Pi installation

On Linux with Python 3.12 or newer installed, keep the `autocleanup` directory intact so the
extension can find `hooks/cleanup.py`. To load it for one run from the repository
root:

```sh
pi --extension "$PWD/autocleanup/pi/index.ts"
```

To load it on every run, add the absolute path to `autocleanup/pi/index.ts` to
the `extensions` array in `~/.pi/agent/settings.json` (or in
`$PI_CODING_AGENT_DIR/settings.json` if you use a custom profile). Restart Pi.

Each Pi runtime gives its Bash tool and `!` or `!!` commands a private `TMPDIR`.
The shared cleanup hook handles the directory on session shutdown.
