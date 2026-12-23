#!/usr/bin/env bash
# Shared by devtools/build.d/*: reads devtools/lib/shared-helpers.txt and copies
# or checks one helper's copies. Source it from the repo root; do not run it.

SHARED_HELPERS_LIST="devtools/lib/shared-helpers.txt"

# Print "src dst" for every copy of one helper (e.g. lib/aidt_paths.py), or
# for every copy with no argument.
shared_copies() {
  local want="${1:-}" src arrow dst
  while read -r src arrow dst || [[ -n "$src" ]]; do
    [[ -z "$src" || "$src" == \#* ]] && continue
    if [[ "$arrow" != "->" || -z "$dst" ]]; then
      echo "build: bad line in $SHARED_HELPERS_LIST: '$src $arrow $dst'; want 'lib/<helper> -> <plugin>/<path>'" >&2
      return 1
    fi
    if [[ -z "$want" || "$src" == "$want" ]]; then
      echo "$src $dst"
    fi
  done <"$SHARED_HELPERS_LIST"
}

# Copy one helper from lib/ into every plugin listed for it, or with --check
# only report copies that are missing or differ. Prints one line on success;
# returns 1 if --check found a problem.
build_helper() {
  local src="$1" mode="${2:-}" status=0 total=0 dst copies changed=()
  if [[ ! -f "$src" ]]; then
    echo "build: $src is missing; it is listed in $SHARED_HELPERS_LIST, so restore it or remove its lines there" >&2
    return 1
  fi
  copies="$(shared_copies "$src")" || return 1
  while read -r _ dst; do
    [[ -n "$dst" ]] || continue
    total=$((total + 1))
    if [[ -f "$dst" ]] && cmp -s "$src" "$dst" &&
      { [[ ! -x "$src" && ! -x "$dst" ]] || [[ -x "$src" && -x "$dst" ]]; }; then
      continue
    fi
    changed+=("${dst%%/*}")
    if [[ "$mode" == --check ]]; then
      if [[ -f "$dst" ]]; then
        echo "    $dst differs from $src in content or executable mode" >&2
      else
        echo "    $dst is missing (should be a copy of $src)" >&2
      fi
      status=1
      continue
    fi
    mkdir -p "$(dirname "$dst")"
    cp -p "$src" "$dst"
  done <<< "$copies"
  if [[ "$total" -eq 0 ]]; then
    echo "build: $SHARED_HELPERS_LIST lists no copies of $src" >&2
    return 1
  fi
  if [[ "$mode" == --check ]]; then
    if [[ "$status" -eq 0 ]]; then
      echo "build --check: $src matches its $total plugin copies"
    else
      echo "build --check: ${#changed[@]} of $total copies of $src are stale; run devtools/build to refresh them, then commit lib/ and the copies together (an edit made in a copy is overwritten: move it into $src first)" >&2
    fi
    return "$status"
  fi
  if [[ -z "${changed[0]:-}" ]]; then
    echo "build: $src -> $total plugins, copies already current"
  else
    echo "build: copied $src -> ${#changed[@]} of $total plugins (${changed[*]}); plugins must be self-contained, so edit lib/, not the copies. Bump the version in each changed plugin's .claude-plugin/plugin.json and add the matching CHANGELOG.md entry, then commit lib/ and the copies together."
  fi
}
