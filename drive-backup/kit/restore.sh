#!/usr/bin/env bash
# Restore a backup into a new or empty folder. Never overwrites files and never changes the backup.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: restore.sh [options] DESTINATION
  DESTINATION       a new or empty folder
  --from REMOTE     read straight from Drive, e.g. gdrive:my-backup
                    (default: the folder this script is in)
  --system-tools    use programs from PATH only, ignoring the bundled copies
  --private         use the encrypted backup (settings and sign-ins); asks for its password
  --snapshot ID     restore an older version (default: latest)
  --include PATH    restore only this file or folder, given by its full original path;
                    may be repeated
  --list            list saved versions and exit
  --check           verify that the backup is complete and undamaged, then exit
                    (reads all of it; run this after downloading in a browser)

rclone is only needed for --from.
EOF
}

# True only for a folder we can read and that holds nothing, hidden files included.
is_empty_dir() {
  local entries
  [[ -d $1 && -r $1 && -x $1 ]] || return 1
  shopt -s nullglob dotglob
  entries=("$1"/*)
  shopt -u nullglob dotglob
  ((${#entries[@]} == 0))
}

# restic reads paths as patterns; escape them so [id].tsx means exactly that file.
literal() { printf '%s' "$1" | sed 's/[][*?\\]/\\&/g'; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
system_tools=0 name=repo from="" snapshot=latest list=0 check=0 lost=0 dest="" include=() wanted=()
while (($#)); do
  case "$1" in
  --from) from="${2:?--from needs a value}"; shift 2 ;;
  --system-tools) system_tools=1; shift ;;
  --private) name=private; shift ;;
  --snapshot) snapshot="${2:?--snapshot needs a value}"; shift 2 ;;
  --include)
    [[ ${2:-} == /* ]] || { echo "--include needs a full path starting with /" >&2; exit 2; }
    if [[ $2 != / ]]; then
      wanted+=("${2%/}")
      include+=(--include "$(literal "${2%/}")")
    fi
    shift 2
    ;;
  --list) list=1; shift ;;
  --check) check=1; shift ;;
  -h | --help) usage; exit ;;
  -*) echo "Unknown option: $1" >&2; exit 2 ;;
  *) [[ -z $dest ]] || { echo "Give one destination" >&2; exit 2; }; dest="$1"; shift ;;
  esac
done
((list || check)) || [[ -n $dest ]] || { usage >&2; exit 2; }

if ((!list && !check)) && [[ -e $dest || -L $dest ]]; then
  is_empty_dir "$dest" || {
    echo "Refusing: $dest already exists and is not an empty folder" >&2
    exit 1
  }
fi

# Downloads from Drive lose the executable bit, so run private copies of the bundled tools.
tools="$(mktemp -d)"
trap 'rm -rf "$tools"' EXIT
for tool in restic rclone; do
  if ((system_tools == 0)) && [[ -f $here/tools/$tool ]]; then
    install -m 755 "$here/tools/$tool" "$tools/$tool"
    # Made for another kind of processor, or damaged: use an installed one instead.
    "$tools/$tool" version >/dev/null 2>&1 || rm -f "$tools/$tool"
  fi
done
PATH="$tools:$PATH"
if ((system_tools)); then
  restic version >/dev/null || { echo "Install a working restic on PATH for --system-tools" >&2; exit 1; }
  if [[ -n $from ]]; then
    rclone version >/dev/null || { echo "Install a working rclone on PATH for --from with --system-tools" >&2; exit 1; }
  fi
fi
command -v restic >/dev/null || { echo "restic is missing or does not run: keep the tools/ folder next to this script, or install restic" >&2; exit 1; }

if [[ -n $from ]]; then
  command -v rclone >/dev/null || { echo "--from needs rclone; without it, download the backup folder and leave out --from" >&2; exit 1; }
  repo="rclone:$from/$name"
else
  repo="$here/$name"
  [[ -d $repo ]] || { echo "No $name/ folder next to this script; use --from REMOTE" >&2; exit 1; }
fi
auth=(--insecure-no-password)
if [[ $name == private ]]; then
  auth=()
  if [[ -z ${RESTIC_PASSWORD:-}${RESTIC_PASSWORD_FILE:-}${RESTIC_PASSWORD_COMMAND:-} ]]; then
    read -rsp "Password of the encrypted backup: " RESTIC_PASSWORD || true
    echo
    [[ -n $RESTIC_PASSWORD ]] || { echo "No password given" >&2; exit 1; }
    export RESTIC_PASSWORD
  fi
else
  unset RESTIC_PASSWORD RESTIC_PASSWORD_FILE RESTIC_PASSWORD_COMMAND # restic refuses a password together with "no password"
fi
# A temporary cache: without one, every folder lookup is a separate, slow request to Drive.
r() { restic "${auth[@]}" --no-lock --cache-dir "$tools/cache" -r "$repo" "$@"; }

if ((list)); then
  r snapshots
fi
if ((check)); then
  r check --read-data
  # restic cannot know about a snapshot whose file is missing, so compare with the list.
  if [[ -z $from && -f $here/snapshots-$name.txt ]]; then
    while IFS= read -r id; do
      [[ -f $repo/snapshots/$id ]] || { echo "Missing from this copy: $name/snapshots/$id" >&2; lost=1; }
    done <"$here/snapshots-$name.txt"
    ((!lost)) || exit 1
  fi
fi
((!list && !check)) || exit 0
r restore "$snapshot" --target "$dest" --overwrite never --verify ${include[@]+"${include[@]}"} # Bash 3.2 calls an empty list unbound
for path in ${wanted[@]+"${wanted[@]}"}; do
  [[ -e $dest$path || -L $dest$path ]] || { echo "Not in this version of the backup: $path" >&2; exit 1; }
done
echo "Restored to $dest"
