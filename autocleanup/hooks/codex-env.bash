# Codex starts a fresh noninteractive Bash for each command.
if [[ ${CODEX_THREAD_ID:-} =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]]; then
    _autocleanup_dir="/tmp/autocleanup-$UID/codex-$CODEX_THREAD_ID"
    if [[ -d $_autocleanup_dir && -O $_autocleanup_dir && ! -L $_autocleanup_dir && -O /tmp/autocleanup-$UID && ! -L /tmp/autocleanup-$UID ]]; then
        export TMPDIR="$_autocleanup_dir"
    fi
    unset _autocleanup_dir
fi
