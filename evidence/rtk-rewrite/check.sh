#!/bin/sh
# Ask `rtk rewrite` (the subcommand RTK's Claude Code hook calls) what it does with SIMPLIFIED forms of the pip, npm,
# pytest and git commands of the corpus recipes (pip typed with and without `python -m`). The recipes' exact commands
# (with --no-index/--find-links, --offline, the pytest -p flags, ...) are checked by check_recipes.py.
# Run inside the RTK image with no network:
#   docker run --rm --network none -v "$PWD:/work" -w /work sob-tool-rtk:<tag> sh evidence/rtk-rewrite/check.sh
# Output: one block per command with the exit code and stdout of `rtk rewrite`.
rtk --version
for c in "python -m pip install black==24.10.0" "pip install black==24.10.0" "npm ls --all" "npm ci" \
         "python -m pytest -v tests" "git log -n 30 --no-merges"; do
  out=$(RTK_TELEMETRY_DISABLED=1 rtk rewrite "$c" 2>/dev/null); rc=$?
  echo "command: $c"
  echo "exit: $rc"
  echo "stdout: $out"
  echo
done
