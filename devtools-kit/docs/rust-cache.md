# Rust compiler cache

In a trusted Rust project, run `devtools/install` once. The kit detects root and nested Cargo manifests, excluding hidden directories, fixtures, vendor, build output and separate Git repositories. Existing installers and manuals stay yours. If you already have a manual, the kit leaves command creation to you. Add this to their setup step from the repository root and document the command in the project's devtools manual.

```sh
python3 devtools/lib/rust_cache.py
```

Setup requires Python 3.12 or newer. If `python3` is missing or too old, the generated installer looks for an existing interpreter on PATH or through uv with downloads disabled. Use a Python 3.12 or newer interpreter when invoking the helper directly. The helper checks the SHA-256 of Mozilla's sccache 0.23.0 archive for Linux (including WSL) or macOS on x86-64 or ARM64. If setup is unavailable, read the warning and continue with ordinary Cargo.

The default applies to the whole trusted account. It adds only `build.rustc-wrapper` to Cargo home's `config` or `config.toml`. Setup and undo refuse symlinks and homes with both names present. Existing wrappers win. The adapter resolves rustup proxies in the checkout so the cache server sees the project toolchain even without a default. No shell profile changes. Set `RUSTC_WRAPPER=` for one uncached command. A missing binary, explicit sccache settings, incremental compilation and server connection failures fall back to the compiler. Keep Cargo's target directory warm. Reuse helps most when dependencies have to build again in another target.

The private `devtools-rust` folder in Cargo home holds the binary, wrapper, rollback metadata and one server's socket and 2 GiB disk cache. Use a local filesystem. A copied adapter bypasses another platform’s binary. Rerun setup to install the verified native executable. Inspect counters with:

```sh
root="${CARGO_HOME:-$HOME/.cargo}/devtools-rust"
SCCACHE_SERVER_UDS="$root/socket" "$root/sccache" --show-stats
```

Run `devtools/install --undo` to restore the previous config. Renaming the file between the two supported names keeps undo available if the contents are unchanged. Rerun setup after moving Cargo home, copying the generated config or deleting the private folder. It repairs the wrapper and points Cargo to the current home. For a moved home, setup or undo removes only the verified stale wrapper line and preserves other edits. In the original home, later config edits or a missing rollback record prevent automatic rollback. In that case remove only the managed wrapper setting by hand. Rollback leaves data and running jobs alone.

## CI

Developer caching bypasses CI. For a trusted job that builds several targets on an isolated worker, use this Bash step before validation. Keep the environment for all Cargo calls in that job.

```sh
export CI=true
CARGO_HOME=$(mktemp -d)
export CARGO_HOME
python3 devtools/lib/rust_cache.py --ci
devtools/validate
```

Use a separate account or disposable runner for untrusted code. Never share a live cache between machines, mount a developer home into a job or publish the Cargo home. For a persistent trusted worker, give each trust boundary its own private local Cargo home. The CI subdirectory is `devtools-ci`. Undo with `--ci --undo` in the same environment. Skip setup for a single cold build with no reuse.
