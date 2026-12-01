#!/bin/sh
# Which files tokenjuice 0.11.2 writes, and where, when run the way the benchmark runs it: `tokenjuice install
# claude-code` in a fresh HOME, then the PreToolUse hook it wrote, then the command the hook returned. Run once with
# the default settings (TOKENJUICE_STATS not set) and once with TOKENJUICE_STATS=off. Every file created or modified
# anywhere on the container's filesystem during each run is listed (find -newer a marker file), split into "inside
# the fresh HOME" and "outside it". Run inside the tokenjuice image with no network:
#   docker run --rm --network none -v "$PWD:/work:ro" -w /work sob-tool-tokenjuice:<tag> sh evidence/tokenjuice-source/stats-writes.sh
set -eu
tokenjuice --version

run() {
  label="$1"; shift
  home="$(mktemp -d /tmp/tj-home.XXXXXX)"
  repo="$(mktemp -d /tmp/tj-repo.XXXXXX)"
  printf 'a\nb\n' > "$repo/file.txt"
  marker="$(mktemp /tmp/tj-marker.XXXXXX)"
  sleep 1
  (
    cd "$repo"
    export HOME="$home" XDG_CONFIG_HOME="$home/.config" XDG_DATA_HOME="$home/.local/share" \
      XDG_CACHE_HOME="$home/.cache" XDG_STATE_HOME="$home/.local/state" "$@"
    tokenjuice install claude-code > /dev/null
    hook="$(python -c "import json,sys; s=json.load(open(sys.argv[1])); print([h['command'] for g in s['hooks']['PreToolUse'] for h in g['hooks']][0])" "$home/.claude/settings.json")"
    for cmd in "ls -la" "ls /does-not-exist"; do
      payload="{\"session_id\": \"sob-measure\", \"hook_event_name\": \"PreToolUse\", \"tool_name\": \"Bash\", \"tool_input\": {\"command\": \"$cmd\"}}"
      new="$(printf '%s' "$payload" | sh -c "$hook" | python -c "import json,sys; print(json.load(sys.stdin)['hookSpecificOutput']['updatedInput']['command'])")"
      sh -c "$new" > /dev/null 2>&1 || true
    done
  )
  echo
  echo "== $label"
  echo "files created or modified inside the fresh HOME ($home -> <HOME>):"
  find "$home" -type f -newer "$marker" | sed "s#^$home#<HOME>#" | sort
  echo "files created or modified outside the fresh HOME (excluding the test repo $repo and /proc, /sys, /dev):"
  find / -xdev \( -path /proc -o -path /sys -o -path /dev -o -path "$home" -o -path "$repo" -o -path "$marker" \) -prune \
    -o -type f -newer "$marker" -print | sort
  echo "(end of list)"
}

run "default settings (TOKENJUICE_STATS not set)"
run "TOKENJUICE_STATS=off" TOKENJUICE_STATS=off
